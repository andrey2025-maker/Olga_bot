"""
Отправка сообщений и фото из Telegram в Avito. Реакция 👍 после отправки.
"""
import logging

from aiogram import Bot, F, Router
from aiogram.types import Message
from aiogram.types.reaction_type_emoji import ReactionTypeEmoji

import database as db
from avito_client import AvitoClient

logger = logging.getLogger(__name__)

router = Router(name="outgoing")

REACTION_SENT = [ReactionTypeEmoji(emoji="👍")]
REACTION_READ = [ReactionTypeEmoji(emoji="💯")]


@router.message(F.chat.type.in_({"group", "supergroup"}), F.message_thread_id)
async def on_topic_message(msg: Message, bot: Bot) -> None:
    """Сообщение или фото в теме — отправить в соответствующий диалог Avito."""
    if not msg.text and not msg.photo:
        return
    chat_id = msg.chat.id
    topic_id = msg.message_thread_id
    if not topic_id:
        return
    mapping = await db.get_avito_chat_by_telegram_message(chat_id, topic_id)
    if not mapping:
        return
    binding_id = mapping["binding_id"]
    account_id = mapping["account_id"]
    avito_chat_id = mapping["avito_chat_id"]
    account = await db.get_account_by_id(account_id)
    if not account:
        return
    client = AvitoClient(account)
    try:
        if msg.photo:
            photo = msg.photo[-1]
            file = await bot.get_file(photo.file_id)
            data = await bot.download_file(file.file_path)
            if data is None:
                await (msg.react(reaction=REACTION_SENT))
                return
            buf = data.read() if hasattr(data, "read") else (data if isinstance(data, bytes) else None)
            if buf and isinstance(buf, bytes):
                image_id = await client.upload_image(buf)
                avito_msg = await client.send_image_message(avito_chat_id, image_id)
            else:
                return
            avito_msg_id = getattr(avito_msg, "id", None) or ""
        else:
            text = (msg.text or "").strip()
            if not text:
                return
            avito_msg = await client.send_message(avito_chat_id, text)
            avito_msg_id = getattr(avito_msg, "id", None) or ""
        created = getattr(avito_msg, "created", None)
        await db.save_message(
            binding_id, avito_chat_id, avito_msg_id,
            chat_id, msg.message_id, topic_id,
            "out", created, is_from_telegram=True, is_read=False,
        )
        await (msg.react(reaction=REACTION_SENT))
    except Exception as e:
        logger.exception("Отправка в Avito: %s", e)
        try:
            await msg.reply("Не удалось отправить в Avito.")
        except Exception:
            pass
