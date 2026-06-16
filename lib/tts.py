"""ElevenLabs Text-to-Speech client for Trainer voice replies."""

import logging
import os

import requests

log = logging.getLogger(__name__)

ELEVENLABS_API_KEY = os.environ.get("ELEVENLABS_API_KEY")
DEFAULT_VOICE_ID = os.environ.get("TRAINER_VOICE_ID", "h9NSQvWZaC4NFusYsxT9")
TTS_MODEL = os.environ.get("ELEVENLABS_TTS_MODEL", "eleven_v3")
OUTPUT_FORMAT = "mp3_44100_64"
TIMEOUT_SECONDS = 60.0
API_URL_TEMPLATE = "https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
MAX_INPUT_CHARS = 6000


class TTSError(RuntimeError):
    pass


def synthesize(text: str, voice_id: str | None = None) -> bytes:
    """Return mp3 bytes for `text` rendered with `voice_id`."""
    if not ELEVENLABS_API_KEY:
        raise TTSError("ELEVENLABS_API_KEY not configured")
    if not text or not text.strip():
        raise TTSError("empty text")

    if len(text) > MAX_INPUT_CHARS:
        log.warning(f"[tts] truncating input {len(text)} -> {MAX_INPUT_CHARS} chars")
        text = text[:MAX_INPUT_CHARS] + " ..."

    voice = voice_id or DEFAULT_VOICE_ID
    payload = {
        "text": text,
        "model_id": TTS_MODEL,
        "voice_settings": {
            "stability": 0.4,
            "similarity_boost": 0.75,
            "style": 0.55,
            "use_speaker_boost": True,
        },
    }
    headers = {
        "xi-api-key": ELEVENLABS_API_KEY,
        "Content-Type": "application/json",
        "Accept": "audio/mpeg",
    }

    try:
        resp = requests.post(
            API_URL_TEMPLATE.format(voice_id=voice),
            headers=headers,
            json=payload,
            params={"output_format": OUTPUT_FORMAT},
            timeout=TIMEOUT_SECONDS,
        )
    except requests.RequestException as e:
        log.error(f"[tts] request failed: {e}")
        raise TTSError(str(e)) from e

    if resp.status_code >= 400:
        log.error(f"[tts] HTTP {resp.status_code}: {resp.text[:300]}")
        raise TTSError(f"ElevenLabs {resp.status_code}: {resp.text[:200]}")

    audio = resp.content
    log.info(f"[tts] ok voice={voice} chars={len(text)} bytes={len(audio)}")
    return audio
