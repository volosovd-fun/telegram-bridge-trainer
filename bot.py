#!/usr/bin/env python3
"""telegram-bridge-trainer — long-polling Telegram adapter for agent-trainer.

Calls agent-trainer via Trinity REST /api/agents/{name}/chat.
Multimodal preprocessing: voice (ElevenLabs Scribe), photo/video/video_note (Gemini).

NOT a webhook. Long-polling pattern (no public URL needed).
DM-ONLY — Trainer is private to Денис; group chats are silently dropped to protect training/health data.
"""

import os
import sys
import time
import logging
import threading
import requests
from pathlib import Path

# Load .env BEFORE lib imports (lib modules read env at module-level)
try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).parent / ".env")
except ImportError:
    pass  # dotenv may not be installed yet on first boot — Trinity exports env directly

# Ensure WORKSPACE-relative imports work
sys.path.insert(0, str(Path(__file__).parent))

from lib import permissions
from lib import tts
from lib.chat_context import context_store
from lib.trinity_client import chat_with_agent
from lib.tg_send import (
    send_message, edit_message, set_reaction, send_chat_action,
    send_voice, get_file, get_file_url, get_me, TG_API,
)
from handlers import text as h_text
from handlers import voice as h_voice
from handlers import photo as h_photo
from handlers import video as h_video
from handlers import document as h_doc

# Voice replies are opt-in per message. Long workout plans are easier to scan
# in text, so above the cap we keep the reply text-only even when requested.
VOICE_MAX_REPLY_CHARS = int(os.environ.get("VOICE_MAX_REPLY_CHARS", "900"))


# Logging
LOG_DIR = Path(os.environ.get("WORKSPACE", "/home/developer")) / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(LOG_DIR / "bot.log"),
    ],
)
log = logging.getLogger("trainer-bridge")


# Globals (set at startup)
BOT_ID: int = 0
BOT_USERNAME: str = ""

# Reset reply when user sends /reset
RESET_REPLY = "Сесію скинуто. Наступне повідомлення стартує нову."


def keep_typing(chat_id: int, stop_event: threading.Event):
    """Background loop to refresh typing/upload action while Trainer processes."""
    while not stop_event.is_set():
        send_chat_action(chat_id, "typing")
        stop_event.wait(4.5)


def clear_session_for_chat(chat_id: int) -> None:
    """Forget Trinity history for this chat — used by /reset command."""
    # Trinity REST API doesn't have a session DELETE for /api/agents/{name}/chat,
    # but Trinity Public Chat API does. For consistency with Trainer's session model
    # (session_id=tg:{chat_id}), we use the public chat API delete endpoint.
    # If TRINITY_PUBLIC_CHAT_TOKEN is not set, we just clear our local context_store.
    public_token = os.environ.get("TRINITY_PUBLIC_CHAT_TOKEN")
    if public_token:
        try:
            url = f"{os.environ.get('TRINITY_API_URL', 'http://trinity-backend:8000')}/api/public/session/{public_token}"
            requests.delete(url, params={"session_id": f"tg:{chat_id}"}, timeout=10)
            log.info(f"[reset] cleared Trinity public session for chat={chat_id}")
        except Exception:
            log.exception(f"[reset] failed to clear Trinity session for chat={chat_id}")
    # Always clear local context_store
    context_store.clear(chat_id)
    log.info(f"[reset] cleared local context_store for chat={chat_id}")


def process_message(update: dict):
    """Main per-update handler."""
    message = update.get("message")
    if not message:
        return  # ignore edited_message, callback_query, etc for V1

    chat = message.get("chat", {})
    chat_id = chat["id"]
    chat_type = chat.get("type", "private")
    from_user = message.get("from", {})
    user_id = from_user.get("id", 0)
    text = message.get("text", "") or message.get("caption", "") or ""
    msg_id = message.get("message_id")

    # 1) DM-only — silently drop group/channel/supergroup messages.
    # Training/health data MUST NOT leak to other users in any group context.
    if chat_type != "private":
        log.info(f"[security] silent drop non-private chat type={chat_type} from user_id={user_id}")
        return

    # 2) Permissions gate — closed-by-default
    if not permissions.is_dm_allowed(user_id):
        log.info(f"[security] silent drop unknown user_id={user_id}")
        return

    role = permissions.role_label(user_id)

    # 3) Determine message type
    msg_type = "text"
    text_for_context = text
    if message.get("voice"):
        msg_type = "voice"
        text_for_context = "[voice note]"
    elif message.get("photo"):
        msg_type = "photo"
        text_for_context = text or "[photo]"
    elif message.get("video"):
        msg_type = "video"
        text_for_context = text or "[video]"
    elif message.get("video_note"):
        msg_type = "video_note"
        text_for_context = "[video note]"
    elif message.get("document"):
        msg_type = "document"
        text_for_context = text or f"[{message['document'].get('file_name', 'document')}]"

    # 4) Always store in chat_context (even before processing — for future recall)
    context_store.add(chat_id, role, text_for_context, msg_type, ts=message.get("date"))

    log.info(f"[handler] from={role}({user_id}) chat={chat_id} type={msg_type}")

    # 5) Handle bridge-level commands BEFORE dispatching to Trainer
    if msg_type == "text":
        cmd = text.strip().lower()
        if cmd == "/reset":
            clear_session_for_chat(chat_id)
            send_message(chat_id, RESET_REPLY, parse_mode=None)
            return
        # /start passes through to Trainer — agent will handle greeting itself

    # 6) Typing keepalive — Telegram нативно показує "пише..." у DM
    stop_typing = threading.Event()
    threading.Thread(target=keep_typing, args=(chat_id, stop_typing), daemon=True).start()

    try:
        # 7) Multimodal preprocessing — convert media to text prefix
        msg_text = ""
        voice_request_text = text
        if msg_type == "voice":
            voice_obj = message["voice"]
            audio_bytes = get_file(voice_obj["file_id"])
            if not audio_bytes:
                send_message(chat_id, "⚠ не зміг завантажити голосове", parse_mode=None)
                return
            duration = voice_obj.get("duration", 0)
            if duration > 600:  # 10 min hard cap V1
                send_message(chat_id, f"⚠ голосове задовге ({duration}s). V1 максимум 10 хв.", parse_mode=None)
                return
            result = h_voice.transcribe(audio_bytes)
            if "error" in result:
                send_message(chat_id, f"⚠ STT помилка: {result['error']}", parse_mode=None)
                return
            voice_request_text = result["transcript"]
            msg_text = h_voice.format_voice_prefix(result["transcript"], result["duration"])

        elif msg_type == "photo":
            photo_arr = message["photo"]
            largest = max(photo_arr, key=lambda p: p.get("file_size", 0))
            img_bytes = get_file(largest["file_id"])
            if not img_bytes:
                send_message(chat_id, "⚠ не зміг завантажити фото", parse_mode=None)
                return
            result = h_photo.describe(img_bytes)
            if "error" in result:
                send_message(chat_id, f"⚠ vision помилка: {result['error']}", parse_mode=None)
                return
            msg_text = h_photo.format_photo_prefix(result["description"])

        elif msg_type == "video":
            video_obj = message["video"]
            file_size = video_obj.get("file_size", 0)
            if file_size > 20 * 1024 * 1024:
                send_message(chat_id, "⚠ відео >20MB. Telegram Bot API limit. Скинь коротше.",
                             parse_mode=None)
                return
            video_bytes = get_file(video_obj["file_id"])
            if not video_bytes:
                send_message(chat_id, "⚠ не зміг завантажити відео", parse_mode=None)
                return
            duration = video_obj.get("duration", 0)
            result = h_video.analyze(video_bytes, mime=video_obj.get("mime_type", "video/mp4"),
                                     duration_seconds=duration)
            if "error" in result:
                send_message(chat_id, f"⚠ video analysis: {result['error']}", parse_mode=None)
                return
            msg_text = h_video.format_video_prefix(result["description"], result["duration"])

        elif msg_type == "video_note":
            vn_obj = message["video_note"]
            video_bytes = get_file(vn_obj["file_id"])
            if not video_bytes:
                send_message(chat_id, "⚠ не зміг завантажити кружечок", parse_mode=None)
                return
            duration = vn_obj.get("duration", 0)
            result = h_video.analyze(video_bytes, mime="video/mp4", duration_seconds=duration)
            if "error" in result:
                send_message(chat_id, f"⚠ video_note: {result['error']}", parse_mode=None)
                return
            msg_text = h_video.format_video_prefix(result["description"], duration, is_video_note=True)

        elif msg_type == "document":
            # Тренер у V1 не приймає файли.
            send_message(
                chat_id,
                "Я поки не приймаю файли. Якщо є питання текстом — напиши, або скинь RPE/деталі сесії текстом чи голосом.",
                parse_mode=None,
            )
            stop_typing.set()
            return

        else:
            # Plain text
            msg_text = text

        # 8) Build payload with role + recent_context, dispatch to Trainer
        preamble = context_store.format_preamble(chat_id, limit=10)
        full_payload = h_text.build_message(role, msg_text, msg_type, preamble)

        response, _ = chat_with_agent(full_payload, session_id=f"tg:{chat_id}")

        user_asked_voice = h_text.wants_voice_reply(voice_request_text)
        voice_intent = user_asked_voice and bool(response)
        short_enough = response and len(response) <= VOICE_MAX_REPLY_CHARS

        if voice_intent and short_enough:
            stop_typing.set()
            send_chat_action(chat_id, "record_voice")
            try:
                audio = tts.synthesize(response)
                sent = send_voice(chat_id, audio)
                if sent:
                    log.info(f"[voice] sent chat={chat_id} reason=user_request chars={len(response)}")
                    return
                log.error(f"[voice] sendVoice failed for chat={chat_id}; falling back to text")
            except tts.TTSError as e:
                log.error(f"[voice] TTS failed for chat={chat_id}: {e}")
                send_message(chat_id, "⚠ TTS не спрацював — відповідь текстом нижче.",
                             parse_mode=None)
            send_message(chat_id, response, parse_mode="Markdown")
        else:
            if voice_intent and not short_enough:
                log.info(
                    f"[voice] skip_too_long chat={chat_id} chars={len(response)} "
                    f"limit={VOICE_MAX_REPLY_CHARS}"
                )
            send_message(chat_id, response or "...", parse_mode="Markdown")

    except requests.Timeout:
        send_message(chat_id, "⚠ запит затягнувся (>180s). Спробуй ще раз.", parse_mode=None)
    except Exception as e:
        log.exception("[handler] unhandled error")
        send_message(chat_id, f"⚠ помилка: {type(e).__name__}", parse_mode=None)
    finally:
        stop_typing.set()


def long_poll_loop():
    """Main polling loop."""
    offset = 0
    log.info(f"[main] starting long-poll loop, offset={offset}")
    while True:
        try:
            resp = requests.get(
                f"{TG_API}/getUpdates",
                params={"offset": offset, "timeout": 30},
                timeout=35,
            )
            resp.raise_for_status()
            data = resp.json()
            if not data.get("ok"):
                log.error(f"[main] getUpdates not ok: {data}")
                time.sleep(5)
                continue
            updates = data.get("result", [])
            for upd in updates:
                offset = max(offset, upd["update_id"] + 1)
                try:
                    process_message(upd)
                except Exception:
                    log.exception("[main] error processing update")
        except requests.RequestException as e:
            log.warning(f"[main] poll error: {e}")
            time.sleep(5)


def main():
    global BOT_ID, BOT_USERNAME

    # Validate config
    permissions.assert_config()

    # Get bot identity
    me = get_me()
    BOT_ID = me["id"]
    BOT_USERNAME = me["username"]
    log.info(f"[main] Bot @{BOT_USERNAME} (id={BOT_ID}) is ready!")
    log.info(f"[main] DM whitelist: {len(permissions.ALLOWED_DM_USER_IDS)} users")

    # Polling
    long_poll_loop()


if __name__ == "__main__":
    main()
