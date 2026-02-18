"""
Точка входа: инициализация БД, бот, роутеры, фоновый опрос синхронизации и статуса прочтения.
"""
import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage

import database as db
from config import BOT_TOKEN, POLL_INTERVAL_SEC, READ_STATUS_POLL_SEC
from handlers import admin_router, group_router, outgoing_router
from sync import run_poll_sync, run_read_status_poll

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


async def poll_worker(bot: Bot) -> None:
    """Фоновый цикл: опрос новых сообщений и статуса прочтения по всем привязкам."""
    while True:
        try:
            bindings = await db.list_bindings()
            for b in bindings:
                bid = b["id"]
                try:
                    await run_poll_sync(bot, bid)
                except Exception as e:
                    logger.exception("poll_sync binding %s: %s", bid, e)
                try:
                    await run_read_status_poll(bot, bid)
                except Exception as e:
                    logger.exception("read_status binding %s: %s", bid, e)
        except Exception as e:
            logger.exception("poll_worker: %s", e)
        await asyncio.sleep(POLL_INTERVAL_SEC)


async def main() -> None:
    if not BOT_TOKEN:
        raise SystemExit("Задайте AVITO_BOT_TOKEN в окружении.")
    await db.init_db()
    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(admin_router)
    dp.include_router(group_router)
    dp.include_router(outgoing_router)
    asyncio.create_task(poll_worker(bot))
    logger.info("Бот запущен.")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
