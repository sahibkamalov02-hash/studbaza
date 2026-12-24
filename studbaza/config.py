"""Настройки из переменных окружения или файла .env."""
import os
from dataclasses import dataclass
from datetime import timedelta, timezone
from pathlib import Path

TASHKENT = timezone(timedelta(hours=5))


def load_env(path=".env"):
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text("utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            value = value.strip()
            if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            os.environ.setdefault(key.strip(), value)


@dataclass(frozen=True)
class Config:
    data_dir: Path
    client_token: str = ""
    staff_token: str = ""
    payment_details: str = ""
    owner_id: int | None = None
    admin_chat_id: int | None = None
    team_channel_id: int | None = None
    anthropic_key: str = ""
    lilbro_model: str = "claude-opus-5-6"
    lilbro_daily_limit: int = 40
    bot_username: str = ""
    site_port: int = 8080


def load() -> Config:
    load_env()

    def text(name):
        return os.getenv(name, "").strip()

    def number(name):
        try:
            return int(text(name)) if text(name) else None
        except ValueError:
            raise SystemExit(f"{name} в файле .env должен быть числом")

    return Config(
        data_dir=Path(text("DATA_DIR") or "data"),
        client_token=text("CLIENT_BOT_TOKEN"),
        staff_token=text("STAFF_BOT_TOKEN"),
        payment_details=text("PAYMENT_DETAILS"),
        owner_id=number("OWNER_ID"),
        admin_chat_id=number("ADMIN_CHAT_ID"),
        team_channel_id=number("TEAM_CHANNEL_ID"),
        bot_username=text("CLIENT_BOT_USERNAME").lstrip("@"),
        site_port=number("SITE_PORT") or Config.site_port,
        anthropic_key=text("ANTHROPIC_API_KEY"),
        lilbro_model=text("LILBRO_MODEL") or Config.lilbro_model,
        lilbro_daily_limit=number("LILBRO_DAILY_LIMIT") or Config.lilbro_daily_limit,
    )
