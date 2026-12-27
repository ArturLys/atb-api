"""Session persistence, phone normalization, and PKCE helpers for atb-api."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import sys
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

DEFAULT_CONFIG_DIR = Path.home() / ".config" / "atb"
DEFAULT_SESSION_FILE = DEFAULT_CONFIG_DIR / "session.json"
PKCE_CHARSET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"


def env_int(name: str) -> int | None:
    """Integer env var; blank or unfilled ("${user_config.shop_id}") counts as not set."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    if not raw.isdigit():
        print(f"atb: ignoring {name}={raw!r}, expected a number", file=sys.stderr)
        return None
    return int(raw)


def normalize_phone(phone: str) -> str:
    """Normalize Ukrainian phone input to E.164 (+380XXXXXXXXX)."""
    digits = re.sub(r"\D", "", phone.strip())
    if len(digits) == 10 and digits.startswith("0"):
        digits = "38" + digits
    elif len(digits) == 9:
        digits = "380" + digits
    elif len(digits) == 11 and digits.startswith("80"):
        digits = "3" + digits
    if len(digits) != 12 or not digits.startswith("380"):
        raise ValueError(
            f"Expected Ukrainian phone number (+380XXXXXXXXX or 0XXXXXXXXX), got {phone!r}"
        )
    return f"+{digits}"


def generate_pkce(length: int = 128) -> tuple[str, str]:
    """Generate RFC 7636 PKCE (code_verifier, S256 code_challenge)."""
    verifier = "".join(secrets.choice(PKCE_CHARSET) for _ in range(length))
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


class AtbSession(BaseModel):
    """Persisted ATB OIDC session and pickup shop pin (local only, never committed)."""

    access_token: str | None = None
    refresh_token: str | None = None
    id_token: str | None = None
    expires_at: float | None = None
    phone: str | None = None
    sms_token: str | None = None
    sms_token_expires_at: float | None = None
    city_id: int | None = None
    shop_id: int | None = None
    is_over_18: bool = False
    user: dict[str, Any] = Field(default_factory=dict)

    @property
    def is_authenticated(self) -> bool:
        return bool(self.id_token or self.access_token)


class SessionStore:
    """Loads and saves AtbSession with environment variable overrides."""

    def __init__(self, path: str | Path | None = None) -> None:
        env_path = os.environ.get("ATB_SESSION_FILE")
        self.path = Path(path or env_path or DEFAULT_SESSION_FILE)

    def load(self) -> AtbSession:
        """Load session JSON and overlay ATB_* env vars."""
        data: dict[str, Any] = {}
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                data = {}
        session = AtbSession.model_validate(data)
        if env_tok := os.environ.get("ATB_TOKEN"):
            session.access_token = env_tok.strip()
        if env_ref := os.environ.get("ATB_REFRESH_TOKEN"):
            session.refresh_token = env_ref.strip()
        if (env_city := env_int("ATB_CITY_ID")) is not None:
            session.city_id = env_city
        if (env_shop := env_int("ATB_SHOP_ID")) is not None:
            session.shop_id = env_shop
        if env_age := os.environ.get("ATB_OVER_18", "").strip().lower():
            session.is_over_18 = env_age in ("1", "true", "yes")
        if env_phone := os.environ.get("ATB_PHONE"):
            session.phone = env_phone.strip()
        return session

    def save(self, session: AtbSession) -> Path:
        """Persist session JSON safely."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(session.model_dump(mode="json"), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        if os.name == "posix":
            os.chmod(self.path, 0o600)
        return self.path

    def clear_tokens(self) -> None:
        """Clear auth tokens while keeping pinned city_id/shop_id."""
        session = self.load()
        session.access_token = None
        session.refresh_token = None
        session.id_token = None
        session.expires_at = None
        session.sms_token = None
        self.save(session)
