"""
config.py - reads providers.yaml and .env and builds the list of "slots".

A slot = one provider + one model + one API key. The router tries slots in the order they appear.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

import yaml

DEFAULTS = {"port": 8787, "default_cooldown_seconds": 60, "daily_cooldown_minutes": 30,
            "server_error_cooldown_seconds": 30, "request_timeout_seconds": 120, "max_wait_seconds": 0}


@dataclass
class Slot:
    provider: str
    base_url: str
    model: str
    key: str
    rpm: int = 0              # 0 = no limit of our own
    daily_tokens: int = 0     # 0 = no limit of our own
    # ---- live state (changes while running)
    cooldown_until: float = 0.0
    disabled: str = ""        # reason, if switched off for this session
    ok: int = 0
    failed: int = 0
    tokens_today: int = 0
    day: str = ""
    sent: list = field(default_factory=list)  # timestamps of recent requests (for rpm)
    last_error: str = ""

    @property
    def name(self) -> str:
        return f"{self.provider}/{self.model}"

    @property
    def key_hint(self) -> str:
        return "..." + self.key[-4:] if len(self.key) >= 8 else "(short key)"


def load_env(path: str) -> None:
    """Tiny .env reader: KEY=VALUE lines. Real environment variables win."""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def write_env_value(path: str, name: str, value: str) -> None:
    """Set NAME=value in a .env file, keeping every other line (and comments) as they are."""
    lines = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    new = f"{name}={value}"
    for i, line in enumerate(lines):
        if line.split("=", 1)[0].strip() == name and "=" in line and not line.lstrip().startswith("#"):
            lines[i] = new
            break
    else:
        lines.append(new)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    os.environ[name] = value


def split_keys(value: str) -> list[str]:
    return [k.strip() for k in re.split(r"[,\s]+", value or "") if k.strip()]


def parse_openrouter_free(models_json: dict, limit: int = 6) -> list[str]:
    """From OpenRouter's /models answer, pick FREE models (price 0), coding-looking ones first."""
    free = []
    for m in models_json.get("data", []):
        p = m.get("pricing") or {}
        try:
            if float(p.get("prompt", 1)) == 0 and float(p.get("completion", 1)) == 0:
                free.append(m)
        except (TypeError, ValueError):
            continue
    def score(m):
        mid = m.get("id", "").lower()
        coder = 0 if ("coder" in mid or "code" in mid) else 1
        return (coder, -(m.get("context_length") or 0))
    free.sort(key=score)
    return [m["id"] for m in free[:limit]]


def load_config(path: str, fetch_json=None):
    """
    Returns (settings, slots, skipped) where skipped explains providers left out
    (no key found, etc). fetch_json(url) is injectable for tests.
    """
    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    settings = {**DEFAULTS, **(raw.get("settings") or {})}
    slots: list[Slot] = []
    skipped: list[str] = []
    for pname, p in (raw.get("providers") or {}).items():
        if not isinstance(p, dict) or p.get("enabled", True) is False:
            continue
        keys = split_keys(os.environ.get(p.get("key_env", ""), ""))
        if not keys:
            skipped.append(f"{pname}: no key found (set {p.get('key_env')} in .env)")
            continue
        base = str(p.get("base_url", "")).rstrip("/")
        models = list(p.get("models") or [])
        if p.get("discover") == "openrouter_free":
            try:
                url = base + "/models"
                data = fetch_json(url) if fetch_json else __import__("requests").get(url, timeout=15).json()
                models = parse_openrouter_free(data, int(p.get("max_models", 6))) + models
            except Exception as exc:
                skipped.append(f"{pname}: could not discover free models ({exc}); using the list in the file")
        for m in models:
            if isinstance(m, dict):
                mid, rpm, dt = m["id"], int(m.get("rpm", 0)), int(m.get("daily_tokens", 0))
            else:
                mid, rpm, dt = str(m), int(p.get("rpm", 0)), int(p.get("daily_tokens", 0))
            for key in keys:
                slots.append(Slot(pname, base, mid, key, rpm, dt))
    return settings, slots, skipped
