"""
База данных SQLite: аккаунты Avito, привязки к группам, темы, сообщения (дедупликация).
"""
import aiosqlite
from pathlib import Path

from config import DATABASE_PATH


DB_PATH = Path(DATABASE_PATH)


async def init_db() -> None:
    """Создаёт таблицы при первом запуске."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executescript("""
            CREATE TABLE IF NOT EXISTS accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                client_id TEXT NOT NULL,
                client_secret TEXT NOT NULL,
                access_token TEXT,
                refresh_token TEXT,
                token_expires_at INTEGER,
                avito_user_id INTEGER,
                created_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS group_bindings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
                telegram_chat_id INTEGER NOT NULL,
                UNIQUE(account_id)
            );

            CREATE TABLE IF NOT EXISTS topics (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                binding_id INTEGER NOT NULL REFERENCES group_bindings(id) ON DELETE CASCADE,
                avito_chat_id TEXT NOT NULL,
                telegram_topic_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                last_synced_created INTEGER,
                UNIQUE(binding_id, avito_chat_id)
            );

            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                binding_id INTEGER NOT NULL REFERENCES group_bindings(id) ON DELETE CASCADE,
                avito_chat_id TEXT NOT NULL,
                avito_message_id TEXT NOT NULL,
                telegram_chat_id INTEGER NOT NULL,
                telegram_message_id INTEGER,
                telegram_topic_id INTEGER NOT NULL,
                direction TEXT NOT NULL,
                avito_created INTEGER,
                is_from_telegram INTEGER NOT NULL DEFAULT 0,
                is_read INTEGER NOT NULL DEFAULT 0,
                UNIQUE(binding_id, avito_chat_id, avito_message_id)
            );

            CREATE INDEX IF NOT EXISTS idx_messages_binding_chat ON messages(binding_id, avito_chat_id);
            CREATE INDEX IF NOT EXISTS idx_messages_telegram ON messages(telegram_chat_id, telegram_topic_id, telegram_message_id);
            CREATE INDEX IF NOT EXISTS idx_topics_binding ON topics(binding_id);
        """)
        await db.commit()


# --- Accounts ---

async def add_account(name: str, client_id: str, client_secret: str) -> int:
    """Добавляет аккаунт. Возвращает id."""
    import time
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "INSERT INTO accounts (name, client_id, client_secret, created_at) VALUES (?, ?, ?, ?)",
            (name, client_id, client_secret, int(time.time())),
        )
        await db.commit()
        return cur.lastrowid or 0


async def get_account_by_name(name: str) -> dict | None:
    """Возвращает запись аккаунта по имени или None."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM accounts WHERE name = ?", (name,)
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def get_account_by_id(account_id: int) -> dict | None:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def list_accounts() -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM accounts ORDER BY name") as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]


async def update_account_tokens(
    account_id: int,
    access_token: str,
    refresh_token: str | None,
    token_expires_at: int,
) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """UPDATE accounts SET access_token = ?, refresh_token = ?, token_expires_at = ?
               WHERE id = ?""",
            (access_token, refresh_token, token_expires_at, account_id),
        )
        await db.commit()


async def set_account_avito_user_id(account_id: int, avito_user_id: int) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE accounts SET avito_user_id = ? WHERE id = ?",
            (avito_user_id, account_id),
        )
        await db.commit()


# --- Group bindings ---

async def get_binding_by_account(account_id: int) -> dict | None:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM group_bindings WHERE account_id = ?", (account_id,)
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def get_binding_with_account(binding_id: int) -> dict | None:
    """Возвращает привязку с полями аккаунта (account_id, account_name, avito_user_id и т.д.)."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """SELECT b.*, a.name as account_name, a.client_id, a.client_secret, a.avito_user_id
               FROM group_bindings b JOIN accounts a ON a.id = b.account_id
               WHERE b.id = ?""",
            (binding_id,),
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def get_binding_by_telegram_chat(telegram_chat_id: int) -> dict | None:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM group_bindings WHERE telegram_chat_id = ?", (telegram_chat_id,)
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def create_binding(account_id: int, telegram_chat_id: int) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "INSERT INTO group_bindings (account_id, telegram_chat_id) VALUES (?, ?)",
            (account_id, telegram_chat_id),
        )
        await db.commit()
        return cur.lastrowid or 0


async def list_bindings() -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """SELECT b.*, a.name as account_name, a.avito_user_id
               FROM group_bindings b JOIN accounts a ON a.id = b.account_id"""
        ) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]


# --- Topics ---

async def list_topics(binding_id: int) -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM topics WHERE binding_id = ?", (binding_id,)
        ) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]


async def get_topic_by_avito_chat(binding_id: int, avito_chat_id: str) -> dict | None:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM topics WHERE binding_id = ? AND avito_chat_id = ?",
            (binding_id, avito_chat_id),
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def get_topic_by_telegram(binding_id: int, telegram_topic_id: int) -> dict | None:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM topics WHERE binding_id = ? AND telegram_topic_id = ?",
            (binding_id, telegram_topic_id),
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def upsert_topic(
    binding_id: int,
    avito_chat_id: str,
    telegram_topic_id: int,
    title: str,
    last_synced_created: int | None = None,
) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """INSERT INTO topics (binding_id, avito_chat_id, telegram_topic_id, title, last_synced_created)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(binding_id, avito_chat_id) DO UPDATE SET
                 telegram_topic_id = excluded.telegram_topic_id,
                 title = excluded.title,
                 last_synced_created = COALESCE(excluded.last_synced_created, topics.last_synced_created)""",
            (binding_id, avito_chat_id, telegram_topic_id, title, last_synced_created),
        )
        await db.commit()


async def update_topic_last_synced(binding_id: int, avito_chat_id: str, last_synced_created: int) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """UPDATE topics SET last_synced_created = ?
               WHERE binding_id = ? AND avito_chat_id = ?""",
            (last_synced_created, binding_id, avito_chat_id),
        )
        await db.commit()


# --- Messages (dedup) ---

async def message_exists(binding_id: int, avito_chat_id: str, avito_message_id: str) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT 1 FROM messages WHERE binding_id = ? AND avito_chat_id = ? AND avito_message_id = ?",
            (binding_id, avito_chat_id, avito_message_id),
        ) as cur:
            return (await cur.fetchone()) is not None


async def save_message(
    binding_id: int,
    avito_chat_id: str,
    avito_message_id: str,
    telegram_chat_id: int,
    telegram_message_id: int | None,
    telegram_topic_id: int,
    direction: str,
    avito_created: int | None,
    is_from_telegram: bool = False,
    is_read: bool = False,
) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """INSERT OR IGNORE INTO messages
               (binding_id, avito_chat_id, avito_message_id, telegram_chat_id, telegram_message_id,
                telegram_topic_id, direction, avito_created, is_from_telegram, is_read)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                binding_id,
                avito_chat_id,
                avito_message_id,
                telegram_chat_id,
                telegram_message_id,
                telegram_topic_id,
                direction,
                avito_created,
                1 if is_from_telegram else 0,
                1 if is_read else 0,
            ),
        )
        await db.commit()


async def get_avito_chat_by_telegram_message(
    telegram_chat_id: int, telegram_topic_id: int
) -> dict | None:
    """Возвращает binding_id, account_id и avito_chat_id для темы (по topic_id)."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """SELECT b.id as binding_id, b.account_id, t.avito_chat_id
               FROM group_bindings b
               JOIN topics t ON t.binding_id = b.id
               WHERE b.telegram_chat_id = ? AND t.telegram_topic_id = ?""",
            (telegram_chat_id, telegram_topic_id),
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def get_pending_read_messages(binding_id: int) -> list[dict]:
    """Сообщения, отправленные из Telegram в Avito и ещё не отмеченные как прочитанные."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """SELECT avito_chat_id, avito_message_id, telegram_chat_id, telegram_message_id, telegram_topic_id
               FROM messages WHERE binding_id = ? AND is_from_telegram = 1 AND is_read = 0""",
            (binding_id,),
        ) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]


async def mark_message_read(binding_id: int, avito_chat_id: str, avito_message_id: str) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE messages SET is_read = 1 WHERE binding_id = ? AND avito_chat_id = ? AND avito_message_id = ?",
            (binding_id, avito_chat_id, avito_message_id),
        )
        await db.commit()


async def find_telegram_message_for_avito(
    binding_id: int, avito_chat_id: str, avito_message_id: str
) -> tuple[int, int] | None:
    """Возвращает (telegram_chat_id, telegram_message_id) или None."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT telegram_chat_id, telegram_message_id FROM messages WHERE binding_id = ? AND avito_chat_id = ? AND avito_message_id = ? AND telegram_message_id IS NOT NULL",
            (binding_id, avito_chat_id, avito_message_id),
        ) as cur:
            row = await cur.fetchone()
            return (row[0], row[1]) if row else None
