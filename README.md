# telegram-bridge-trainer

**Тонкий long-polling Telegram-адаптер** для `agent-trainer` (мізки Тренера).

> Адаптовано з `telegram-bridge-finance` (production у Денисовій фліті).

## Що робить

- Слухає Telegram через `getUpdates` long-polling (без webhook, без публічного URL).
- **DM-only** — group chats silently dropped. Тренувальні та медичні дані не виходять за межі особистого DM з Денисом.
- Whitelist на `user_id` — closed-by-default, незнайомі тихо ignored.
- Multimodal preprocessing:
  - **Voice** — ElevenLabs Scribe v2 (українська) → `[голосове 0:30]: {text}`. Денис може диктувати RPE/деталі сесії голосом.
  - **Voice replies** — якщо Денис пише/диктує голосом або просить “озвуч/голосом/voice”, bridge генерує коротку відповідь через ElevenLabs TTS і надсилає її як Telegram voice. Довгі плани лишаються текстом.
  - **Photo/video** — Gemini 2.5 Flash (резерв на майбутнє — селфі прогресу, відео техніки)
  - **PDF/документи** — у V1 не приймаємо.
- `/reset` — clear Trinity session for chat.
- Викликає мізки через Trinity REST `/api/agents/agent-trainer/chat` з `session_id=tg:{chat_id}`.

## Архітектура

```
Telegram → telegram-bridge-trainer (long-polling, DM-only)
                                  ↓
              POST /api/agents/agent-trainer/chat (180s timeout)
                                  ↓
              agent-trainer (мізки, Opus 4.7)
              github.com/volosovd-fun/agent-trainer
```

**Cron flow (V1.1):** не йде через bridge — Trinity scheduled task шле task_prompt прямо до агента, агент через `lib/tg.py` надсилає ініційоване повідомлення Денису напряму.

## Setup

1. **BotFather:** `/newbot` → token. `/setjoingroups → DISABLE`.
2. **Trinity create:** `mcp__trinity__create_agent` з `template:"github:volosovd-fun/telegram-bridge-trainer"`, `runtime_model: "claude-opus-4-7"`.
3. **Inject credentials:** `TELEGRAM_BOT_TOKEN`, `ALLOWED_DM_USER_IDS=245649`, `ELEVENLABS_API_KEY`, `GEMINI_API_KEY`.
4. **Permissions hygiene** (Денис руками в Trinity UI): `bridge → agent-trainer` має право викликати.
5. **Verify:** `docker exec agent-telegram-bridge-trainer tail logs/bot.log` → `Bot @<name> is ready!`.
