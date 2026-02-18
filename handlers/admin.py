"""
Команды администратора: !добавить (пошаговый ввод имени, client_id, client_secret).
Только ADMIN_ID может вызывать команды.
"""
import logging

from aiogram import Bot, F, Router
from aiogram.types import Message
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup

import database as db
from avito_client import validate_credentials
from config import ADMIN_ID

logger = logging.getLogger(__name__)

router = Router(name="admin")


def is_admin(user_id: int) -> bool:
    return user_id == ADMIN_ID


class AddAccountStates(StatesGroup):
    name = State()
    client_id = State()
    client_secret = State()


@router.message(F.text.func(lambda t: t and t.strip().lower() == "!добавить"), F.chat.type == "private")
async def cmd_add_start(msg: Message, state: FSMContext) -> None:
    if not is_admin(msg.from_user.id):
        await msg.answer("У вас нет доступа.")
        return
    await state.set_state(AddAccountStates.name)
    await msg.answer("Введите имя аккаунта.")


@router.message(AddAccountStates.name, F.text)
async def add_account_name(msg: Message, state: FSMContext) -> None:
    if not is_admin(msg.from_user.id):
        await msg.answer("У вас нет доступа.")
        return
    name = (msg.text or "").strip()
    if not name:
        await msg.answer("Имя не может быть пустым. Введите имя аккаунта.")
        return
    existing = await db.get_account_by_name(name)
    if existing:
        await msg.answer(f"Аккаунт с именем «{name}» уже существует. Введите другое имя.")
        return
    await state.update_data(account_name=name)
    await state.set_state(AddAccountStates.client_id)
    await msg.answer("Введите client_id.")


@router.message(AddAccountStates.client_id, F.text)
async def add_account_client_id(msg: Message, state: FSMContext) -> None:
    if not is_admin(msg.from_user.id):
        await msg.answer("У вас нет доступа.")
        return
    client_id = (msg.text or "").strip()
    if not client_id:
        await msg.answer("Введите client_id.")
        return
    await state.update_data(client_id=client_id)
    await state.set_state(AddAccountStates.client_secret)
    await msg.answer("Введите client_secret.")


@router.message(AddAccountStates.client_secret, F.text)
async def add_account_client_secret(msg: Message, state: FSMContext) -> None:
    if not is_admin(msg.from_user.id):
        await msg.answer("У вас нет доступа.")
        return
    client_secret = (msg.text or "").strip()
    if not client_secret:
        await msg.answer("Введите client_secret.")
        return
    data = await state.get_data()
    name = data["account_name"]
    client_id = data["client_id"]
    await state.clear()

    # Проверка валидности токена Avito
    try:
        ok = await validate_credentials(client_id, client_secret)
        if not ok:
            await msg.answer("Неверные client_id или client_secret. Аккаунт не добавлен.")
            return
    except Exception as e:
        logger.exception("Ошибка проверки Avito: %s", e)
        await msg.answer("Ошибка при проверке учётных данных Avito. Аккаунт не добавлен.")
        return

    try:
        await db.add_account(name, client_id, client_secret)
        await msg.answer(f"Аккаунт «{name}» успешно добавлен и готов к подключению.")
    except Exception as e:
        logger.exception("Ошибка сохранения аккаунта: %s", e)
        await msg.answer("Ошибка при сохранении аккаунта.")


@router.message(F.chat.type == "private", F.text, F.text.func(lambda t: (t or "").strip().startswith(("!", "/"))))
async def reject_non_admin_commands(msg: Message) -> None:
    """Любые команды в личке от не-админа — отказ (регистрируется последним)."""
    if is_admin(msg.from_user.id):
        return
    await msg.answer("У вас нет доступа.")
