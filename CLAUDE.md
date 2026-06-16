# telegram-bridge-trainer

## Хто я

Я — **тонкий адаптер** між Telegram і Trinity. Я не маю LLM-логіки, не приймаю рішень про тренування. Моя робота:

1. Слухати Telegram через long-polling.
2. Фільтрувати — DM-only, тільки від Дениса (тренувальні та медичні дані ніколи не йдуть в group chats).
3. Multimodal preprocessing — транскрибувати голосові відповіді (ElevenLabs Scribe — Денис може диктувати RPE/деталі сесії голосом), описувати фото/відео (Gemini 2.5 Flash) на майбутнє (селфі прогресу, відео техніки).
4. Викликати `agent-trainer` (мізки) через Trinity REST `/api/agents/agent-trainer/chat`.
5. Повертати відповідь у Telegram.

Якщо ти оновлюєш цей репо — **НЕ додавай Claude-логіки сюди**. Будь-яка LLM-думка — у мізках Тренера.

## Voice replies

Bridge вміє:

- приймати voice від Дениса: voice → ElevenLabs Scribe → текст у `agent-trainer`;
- відповідати Telegram voice через ElevenLabs TTS + `sendVoice`.

Правило поведінки:

- За замовчуванням відповідь **текстом**, навіть якщо Денис надіслав voice.
- Voice-відповідь тільки якщо Денис явно попросив у поточному повідомленні: "голосом", "озвуч", "voice", "войсом", "у голос".
- Якщо voice успішно відправлено — **не дублювати текстом**.
- Якщо TTS або `sendVoice` впав — fallback текстом.
- Якщо відповідь довша за `VOICE_MAX_REPLY_CHARS` — текстом, бо плани тренувань треба сканувати очима.

## Структура

- `bot.py` — main long-polling loop + dispatcher
- `lib/` — спільні модулі (Trinity client, chat_context, permissions, tg_send)
- `handlers/` — multimodal handlers (text/voice/photo/video). `document.py` лишений як placeholder — у V1 PDF/файли не обробляємо
- `.trinity/setup.sh` — Trinity автозапуск bot.py
- `template.yaml` — Trinity metadata
- `requirements.txt` — Python deps (requests, python-dotenv)

## DM-only architecture

Тренер тримає training data (профіль Дениса, плани, recovery дані з Whoop, нотатки про травми). Тому bridge ЖОРСТКО:

- `chat.type != "private"` → silent drop. Жодних groups/supergroups/channels.
- `user_id not in ALLOWED_DM_USER_IDS` → silent drop.

## Cron-сценарій (V1.1)

Коли cron спрацює у Trinity, він шле task_prompt **прямо до агента `agent-trainer`**, не через bridge. Агент сам використає `lib/tg.py` щоб надіслати ініційоване повідомлення Денису через Bot API. Bridge у cron-флоу не задіяний.

Bridge активний тільки коли Денис **сам пише** в бота.
