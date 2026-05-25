"""Permission gates for telegram-bridge-trainer.

Closed-by-default: unknown user_ids → silent drop. Trainer is private to Денис only.
DM only — no group support (training/health data must not leak to other group members).
"""

import os
import logging

log = logging.getLogger(__name__)


def _parse_csv_ids(env_var: str) -> set[int]:
    raw = os.environ.get(env_var, "").strip()
    if not raw:
        return set()
    out = set()
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            out.add(int(part))
        except ValueError:
            log.warning(f"[permissions] non-int in {env_var}: {part!r}")
    return out


# Loaded at startup
ALLOWED_DM_USER_IDS = _parse_csv_ids("ALLOWED_DM_USER_IDS")


def assert_config():
    """Fail-fast if no allowed users configured."""
    if not ALLOWED_DM_USER_IDS:
        raise RuntimeError(
            "[permissions] No allowed users configured. "
            "Set ALLOWED_DM_USER_IDS in env (CSV of Telegram user_ids)."
        )
    log.info(f"[permissions] DM whitelist: {len(ALLOWED_DM_USER_IDS)} users")


def is_dm_allowed(user_id: int) -> bool:
    return user_id in ALLOWED_DM_USER_IDS


def role_label(user_id: int) -> str:
    """Return short role label for logs and role-prefix injection."""
    # Single-tenant: any allowed user is treated as Денис.
    # If we add family later, this will need expansion (and a separate profile per chat_id).
    if user_id in ALLOWED_DM_USER_IDS:
        return "Денис"
    return "Невідомий"
