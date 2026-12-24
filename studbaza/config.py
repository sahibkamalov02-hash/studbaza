"""Настройки из переменных окружения или файла .env."""
import os
from dataclasses import dataclass
from pathlib import Path


def load_env(path=".env"):
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text("utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


@dataclass(frozen=True)
class Config:
    data_dir: Path
    token: str = ""
    payment_details: str = ""
    admin_chat_id: int | None = None


def load() -> Config:
    load_env()
    chat = os.getenv("ADMIN_CHAT_ID", "").strip()
    return Config(
        data_dir=Path(os.getenv("DATA_DIR") or "data"),
        token=os.getenv("CLIENT_BOT_TOKEN", "").strip(),
        payment_details=os.getenv("PAYMENT_DETAILS", "").strip(),
        admin_chat_id=int(chat) if chat else None,
    )
