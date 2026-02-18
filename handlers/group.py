"""
Команда в группе: !подключить — пошагово ввод имени аккаунта, затем запуск синхронизации.
Проверка: группа с темами, аккаунт существует и не подключён к другой группе.
"""
import logging

from aiogram import Bot, F, Router
from aiogram.types import Message
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup

import database as db
from config import ADMIN_ID

logger = logging.getLogger(__name__)

router = Router(name="group")


def is_admin(user_id: int) -> bool:
    return user_id == ADMIN_ID


class ConnectStates(StatesGroup):
    account_name = State()


@router.message(F.text.func(lambda t: t and t.strip().lower() == "!подключить"), F.chat.type.in_({"group", "supergroup"}))
async def cmd_connect_start(msg: Message, state: FSMContext, bot: Bot) -> None:
    if not is_admin(msg.from_user.id):
        await msg.answer("У вас нет доступа.")
        return
    # Проверка: у группы должны быть темы (is_forum)
    chat = await bot.get_chat(msg.chat.id)
    if not getattr(chat, "is_forum", False):
        await msg.answer("В этой группе нужно включить темы (Topics). Включите темы в настройках группы.")
        return
    # Проверка: бот должен быть админом с правом управлять темами
    try:
        me = await bot.get_chat_member(msg.chat.id, (await bot.get_me()).id)
        if not getattr(me, "can_manage_topics", True):
            await msg.answer("Выдайте боту право «Управление темами» (Manage topics) в настройках администраторов.")
            return
    except Exception as e:
        logger.warning("Проверка прав бота: %s", e)
    await state.set_state(ConnectStates.account_name)
    await msg.answer("Введите имя аккаунта.")


@router.message(ConnectStates.account_name, F.text, F.chat.type.in_({"group", "supergroup"}))
async def connect_account_name(msg: Message, state: FSMContext, bot: Bot) -> None:
    if not is_admin(msg.from_user.id):
        await msg.answer("У вас нет доступа.")
        return
    name = (msg.text or "").strip()
    if not name:
        await msg.answer("Введите имя аккаунта.")
        return
    await state.clear()

    account = await db.get_account_by_name(name)
    if not account:
        await msg.answer(f"Аккаунт «{name}» не найден. Добавьте его командой !добавить в личку бота.")
        return

    existing_binding = await db.get_binding_by_account(account["id"])
    if existing_binding and existing_binding["telegram_chat_id"] != msg.chat.id:
        await msg.answer("Этот аккаунт уже подключён к другой группе. Один аккаунт — одна группа.")
        return

    if existing_binding and existing_binding["telegram_chat_id"] == msg.chat.id:
        # Уже подключён — если тем ещё нет (синхронизация падала), запускаем снова
        topics = await db.list_topics(existing_binding["id"])
        if not topics:
            await msg.answer("Синхронизация возобновлена. Создаём темы (смотрите логи в терминале).")
            import asyncio
            from sync import run_initial_sync
            asyncio.create_task(run_initial_sync(bot, existing_binding["id"]))
        else:
            await msg.answer("Этот аккаунт уже подключён к этой группе. Синхронизация уже идёт.")
        return

    try:
        binding_id = await db.create_binding(account["id"], msg.chat.id)
        await msg.answer("Началась синхронизация. Создаём темы (смотрите логи в терминале).")
        # Запуск первичной синхронизации в фоне
        import asyncio
        from sync import run_initial_sync
        asyncio.create_task(run_initial_sync(bot, binding_id))
    except Exception as e:
        logger.exception("Ошибка подключения: %s", e)
        await msg.answer("Ошибка при подключении. Попробуйте позже.")
