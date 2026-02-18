"""
Конфигурация бота. Переменные берутся из окружения или из файла .env в корне проекта.
"""
import os
from pathlib import Path

# Загружаем .env из папки с проектом (рядом с config.py / main.py)
try:
    from dotenv import load_dotenv
    _env_path = Path(__file__).resolve().parent / ".env"
    load_dotenv(_env_path)
except ImportError:
    # Установите: pip install python-dotenv
    pass

# ID администратора Telegram — только он может управлять ботом (обязательно задать!)
ADMIN_ID: int = int(os.environ.get("AVITO_BOT_ADMIN_ID", "0"))

# Токен бота Telegram
BOT_TOKEN: str = os.environ.get("AVITO_BOT_TOKEN", "")

# Путь к базе SQLite
DATABASE_PATH: str = os.environ.get("AVITO_BOT_DB", "avito_sync.db")

# Интервал опроса новых сообщений Avito (секунды)
POLL_INTERVAL_SEC: int = int(os.environ.get("AVITO_POLL_INTERVAL", "25"))

# Интервал проверки статуса прочтения (секунды)
READ_STATUS_POLL_SEC: int = int(os.environ.get("AVITO_READ_POLL_INTERVAL", "30"))
