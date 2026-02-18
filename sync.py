"""
Синхронизация Avito → Telegram: создание тем, перенос сообщений и фото от старых к новым.
Дедупликация по avito_message_id. Свои сообщения не пересылаем обратно.
"""
import asyncio
import logging
import time
from datetime import datetime, timezone, timedelta
from typing import Any

# Екатеринбург UTC+5 для отображения времени в сообщениях
EKATERINBURG_TZ = timezone(timedelta(hours=5))

from aiogram import Bot
from aiogram.exceptions import TelegramRetryAfter

from avito_api.messenger.models import MessageDirection

import database as db
from avito_client import AvitoClient

logger = logging.getLogger(__name__)

DATE_FMT = "%d.%m.%y %H:%M"


def _format_time(ts: int | None) -> str:
    """Время в часовом поясе Екатеринбурга (UTC+5)."""
    if ts is None:
        return ""
    try:
        return datetime.fromtimestamp(ts, tz=EKATERINBURG_TZ).strftime(DATE_FMT)
    except Exception:
        return ""


def _chat_topic_title(chat: Any, our_user_id: int) -> str:
    """Название темы: только имя собеседника."""
    client_name = "Клиент"
    for u in getattr(chat, "users", []) or []:
        uid = getattr(u, "id", None)
        if uid is not None and uid != our_user_id:
            client_name = getattr(u, "name", None) or str(uid)
            break
    return (client_name or "Клиент")[:128]


def _message_text_from_content(msg: Any, our_user_id: int) -> tuple[str, bool]:
    """(текст, от_клиента)."""
    content = getattr(msg, "content", None) or (msg.get("content") if isinstance(msg, dict) else None)
    if not content:
        return "(нет текста)", True
    text = getattr(content, "text", None) or (content.get("text") if isinstance(content, dict) else None)
    direction = getattr(msg, "direction", None) or (msg.get("direction") if isinstance(msg, dict) else None)
    from_client = (
        direction != MessageDirection.OUT.value if isinstance(direction, str) else direction != MessageDirection.OUT
    )
    return (text or "").strip() or "(медиа)", from_client


def _get_item_title(chat: Any) -> str | None:
    ctx = getattr(chat, "context", None)
    if not ctx:
        return None
    val = getattr(ctx, "value", None)
    return getattr(val, "title", None) if val else None


async def run_initial_sync(bot: Bot, binding_id: int) -> None:
    """Первичная синхронизация: все чаты → темы, сообщения от старых к новым."""
    try:
        await _run_initial_sync_impl(bot, binding_id)
    except Exception as e:
        logger.exception("Первичная синхронизация завершилась с ошибкой: %s", e)


async def _run_initial_sync_impl(bot: Bot, binding_id: int) -> None:
    binding = await db.get_binding_with_account(binding_id)
    if not binding:
        logger.warning("Привязка %s не найдена", binding_id)
        return
    account = await db.get_account_by_id(binding["account_id"])
    if not account:
        return
    client = AvitoClient(account)
    our_user_id = await client.ensure_user_id()
    telegram_chat_id = binding["telegram_chat_id"]

    logger.info("Первичная синхронизация: загрузка списка чатов Avito...")
    all_chats: list[Any] = []
    offset = 0
    limit = 100
    while True:
        chats_resp = await client.get_chats(limit=limit, offset=offset)
        ch_list = getattr(chats_resp, "chats", None) or []
        if not ch_list:
            break
        all_chats.extend(ch_list)
        if len(ch_list) < limit:
            break
        offset += limit

    # Только диалоги за последние 7 дней
    week_ago = int(time.time()) - 7 * 24 * 3600
    all_chats = [c for c in all_chats if (getattr(c, "created", 0) or 0) >= week_ago]
    # Сортируем от самого старого к новому (в пределах недели)
    all_chats.sort(key=lambda c: getattr(c, "created", 0) or 0)
    total = len(all_chats)
    logger.info(
        "Первичная синхронизация: диалоги за последние 7 дней — %s чатов, создаём темы...",
        total,
    )
    if total == 0:
        return

    for idx, chat in enumerate(all_chats):
        avito_chat_id = getattr(chat, "id", None)
        if not avito_chat_id:
            continue
        title = _chat_topic_title(chat, our_user_id)
        topic = None
        for attempt in range(5):
            try:
                topic = await bot.create_forum_topic(telegram_chat_id, title)
                break
            except TelegramRetryAfter as e:
                wait = (e.retry_after or 20) + 1
                logger.warning("Лимит Telegram, ждём %s сек (тема %s/%s)...", wait, idx + 1, total)
                await asyncio.sleep(wait)
            except Exception as e:
                logger.exception("Создание темы %s (%s/%s): %s", avito_chat_id, idx + 1, total, e)
                break
        if topic is None:
            continue
        telegram_topic_id = topic.message_thread_id
        await db.upsert_topic(binding_id, avito_chat_id, telegram_topic_id, title)
        if (idx + 1) % 10 == 0 or idx == 0:
            logger.info("Создана тема %s/%s: %s", idx + 1, total, title[:50])
        # Задержка между созданием тем (лимит Telegram ~1 тема в 20 сек в чате)
        await asyncio.sleep(20)

        msg_offset = 0
        msg_limit = 100
        messages_sorted: list[Any] = []
        while True:
            try:
                msgs_resp = await client.get_messages(avito_chat_id, limit=msg_limit, offset=msg_offset)
            except Exception as e:
                err_text = str(e)
                if "402" in err_text or "Payment" in err_text or "платеж" in err_text.lower():
                    logger.warning(
                        "get_messages %s: API Avito вернул 402 (Payment Required). "
                        "История сообщений доступна только на платном тарифе. Тема создана, но без истории.",
                        avito_chat_id,
                    )
                else:
                    logger.exception("get_messages %s: %s", avito_chat_id, e)
                break
            messages = getattr(msgs_resp, "messages", None) or []
            if not messages:
                break
            messages_sorted = sorted(messages, key=lambda m: getattr(m, "created", 0) or 0)
            for msg in messages_sorted:
                avito_msg_id = getattr(msg, "id", None)
                if not avito_msg_id:
                    continue
                if await db.message_exists(binding_id, avito_chat_id, avito_msg_id):
                    continue
                created = getattr(msg, "created", None)
                text, from_client = _message_text_from_content(msg, our_user_id)
                client_name = _chat_topic_title(chat, our_user_id)
                prefix = f"🟠 {client_name}" if from_client else "🟢 Мой Avito"
                line = f"— {prefix} 📅 {_format_time(created)}\n{text}"
                try:
                    msg_type = getattr(msg, "type", None) or ""
                    content = getattr(msg, "content", None)
                    if msg_type == "image" and content and getattr(content, "image", None):
                        img = content.image
                        url = None
                        if isinstance(img, dict):
                            sizes = img.get("sizes") or img
                            url = next(iter(sizes.values()), None) if sizes else None
                        else:
                            sizes = getattr(img, "sizes", None) or {}
                            url = next(iter(sizes.values()), None) if sizes else None
                        if url:
                            sent = await bot.send_photo(
                                telegram_chat_id,
                                photo=url,
                                caption=line[:1024],
                                message_thread_id=telegram_topic_id,
                            )
                        else:
                            sent = await bot.send_message(
                                telegram_chat_id, text=line, message_thread_id=telegram_topic_id
                            )
                    else:
                        sent = await bot.send_message(
                            telegram_chat_id, text=line, message_thread_id=telegram_topic_id
                        )
                    await db.save_message(
                        binding_id, avito_chat_id, avito_msg_id,
                        telegram_chat_id, sent.message_id, telegram_topic_id,
                        "in", created, is_from_telegram=False, is_read=False,
                    )
                except Exception as e:
                    logger.exception("Отправка в Telegram %s: %s", avito_msg_id, e)
            msg_offset += len(messages)
            if len(messages) < msg_limit:
                break
        if messages_sorted:
            last_created = max(getattr(m, "created", 0) or 0 for m in messages_sorted)
            await db.update_topic_last_synced(binding_id, avito_chat_id, last_created)

    logger.info("Первичная синхронизация завершена. Создано тем: %s", total)


async def run_poll_sync(bot: Bot, binding_id: int) -> None:
    """Опрос новых сообщений по всем темам привязки. Создаёт темы для новых чатов."""
    binding = await db.get_binding_with_account(binding_id)
    if not binding:
        return
    account = await db.get_account_by_id(binding["account_id"])
    if not account:
        return
    client = AvitoClient(account)
    our_user_id = await client.ensure_user_id()
    telegram_chat_id = binding["telegram_chat_id"]
    topics_list = await db.list_topics(binding_id)
    topic_by_avito: dict[str, dict] = {t["avito_chat_id"]: t for t in topics_list}

    # Собираем до 200 чатов (пагинация), чтобы не пропустить новые диалоги за пределами первой сотни
    ch_list: list[Any] = []
    for off in (0, 100):
        chats_resp = await client.get_chats(limit=100, offset=off)
        part = getattr(chats_resp, "chats", None) or []
        if not part:
            break
        ch_list.extend(part)
        if len(part) < 100:
            break
    week_ago = int(time.time()) - 7 * 24 * 3600

    for chat in ch_list:
        avito_chat_id = getattr(chat, "id", None)
        if not avito_chat_id:
            continue

        topic = topic_by_avito.get(avito_chat_id)
        chat_created = getattr(chat, "created", 0) or 0
        # Для чатов без темы: создаём тему только при недавней активности (чат создан недавно или последнее сообщение за 7 дней)
        if not topic:
            last_msg = getattr(chat, "last_message", None)
            last_msg_created = 0
            if last_msg is not None:
                last_msg_created = getattr(last_msg, "created", 0) or (last_msg.get("created") if isinstance(last_msg, dict) else 0) or 0
            if chat_created < week_ago and last_msg_created < week_ago:
                continue
        just_created_topic = False
        if not topic:
            # Новый чат (темы не было до перезагрузки или это новый диалог): создаём тему и ниже отправим в неё все сообщения
            title = _chat_topic_title(chat, our_user_id)
            topic_obj = None
            for attempt in range(5):
                try:
                    topic_obj = await bot.create_forum_topic(telegram_chat_id, title)
                    break
                except TelegramRetryAfter as e:
                    wait = (e.retry_after or 20) + 1
                    logger.warning("Лимит Telegram при создании темы для нового чата %s, ждём %s сек...", avito_chat_id, wait)
                    await asyncio.sleep(wait)
                except Exception as e:
                    logger.exception("Создание темы для нового чата %s: %s", avito_chat_id, e)
                    break
            if topic_obj is None:
                logger.warning("Не удалось создать тему для нового чата %s", avito_chat_id)
                continue
            telegram_topic_id = topic_obj.message_thread_id
            await db.upsert_topic(binding_id, avito_chat_id, telegram_topic_id, title)
            logger.info("Создана новая тема для чата %s: %s", avito_chat_id, title[:50])
            topic = {"telegram_topic_id": telegram_topic_id}
            topic_by_avito[avito_chat_id] = topic
            just_created_topic = True
        
        telegram_topic_id = topic["telegram_topic_id"]
        last_synced = topic.get("last_synced_created")
        
        # Получаем все новые сообщения с использованием пагинации
        # Останавливаемся, когда находим сообщения старше last_synced_created
        new_ones = []
        msg_offset = 0
        msg_limit = 50
        max_pages = 10  # Ограничение на количество страниц для безопасности
        
        for page in range(max_pages):
            try:
                msgs_resp = await client.get_messages(avito_chat_id, limit=msg_limit, offset=msg_offset)
            except Exception as e:
                err_text = str(e)
                if "402" in err_text or "Payment" in err_text or "платеж" in err_text.lower():
                    logger.debug("get_messages %s: 402 Payment Required (только новые сообщения)", avito_chat_id)
                else:
                    logger.debug("get_messages %s: %s", avito_chat_id, e)
                break
            
            messages = getattr(msgs_resp, "messages", None) or []
            if not messages:
                break
            
            found_old_message = False
            for msg in messages:
                avito_msg_id = getattr(msg, "id", None)
                if not avito_msg_id:
                    continue
                
                # Если сообщение уже обработано, пропускаем
                if await db.message_exists(binding_id, avito_chat_id, avito_msg_id):
                    continue
                
                msg_created = getattr(msg, "created", 0) or 0
                
                # Если есть last_synced и сообщение старше, прекращаем пагинацию
                if last_synced and msg_created <= last_synced:
                    found_old_message = True
                    break
                
                new_ones.append(msg)
            
            # Если нашли старое сообщение или все сообщения уже обработаны, прекращаем
            if found_old_message:
                break
            
            # Если получили меньше сообщений, чем запросили, значит это последняя страница
            if len(messages) < msg_limit:
                break
            
            msg_offset += msg_limit
        
        if not new_ones:
            continue
        
        if just_created_topic:
            logger.info("В новую тему (чат %s) будет отправлено сообщений: %s", avito_chat_id, len(new_ones))
        
        # Сортируем по времени создания (от старых к новым) для правильного порядка
        client_name = _chat_topic_title(chat, our_user_id)
        for msg in sorted(new_ones, key=lambda m: getattr(m, "created", 0) or 0):
            avito_msg_id = getattr(msg, "id", None)
            created = getattr(msg, "created", None)
            text, from_client = _message_text_from_content(msg, our_user_id)
            prefix = f"🟠 {client_name}" if from_client else "🟢 Мой Avito"
            line = f"— {prefix} 📅 {_format_time(created)}\n{text}"
            try:
                msg_type = getattr(msg, "type", None) or ""
                content = getattr(msg, "content", None)
                if msg_type == "image" and content and getattr(content, "image", None):
                    img = content.image
                    url = None
                    if isinstance(img, dict):
                        sizes = img.get("sizes") or img
                        url = next(iter(sizes.values()), None) if sizes else None
                    else:
                        sizes = getattr(img, "sizes", None) or {}
                        url = next(iter(sizes.values()), None) if sizes else None
                    if url:
                        sent = await bot.send_photo(
                            telegram_chat_id, photo=url, caption=line[:1024],
                            message_thread_id=telegram_topic_id,
                        )
                    else:
                        sent = await bot.send_message(
                            telegram_chat_id, text=line, message_thread_id=telegram_topic_id
                        )
                else:
                    sent = await bot.send_message(
                        telegram_chat_id, text=line, message_thread_id=telegram_topic_id
                    )
                await db.save_message(
                    binding_id, avito_chat_id, avito_msg_id,
                    telegram_chat_id, sent.message_id, telegram_topic_id,
                    "in", created, is_from_telegram=False, is_read=False,
                )
                last_created = getattr(msg, "created", 0) or 0
                await db.update_topic_last_synced(binding_id, avito_chat_id, last_created)
            except Exception as e:
                logger.exception("poll send %s: %s", avito_msg_id, e)


async def run_read_status_poll(bot: Bot, binding_id: int) -> None:
    """Проверяет прочтение сообщений в Avito и ставит реакцию 💯 в Telegram."""
    from aiogram.types.reaction_type_emoji import ReactionTypeEmoji
    pending = await db.get_pending_read_messages(binding_id)
    if not pending:
        return
    binding = await db.get_binding_with_account(binding_id)
    if not binding:
        return
    account = await db.get_account_by_id(binding["account_id"])
    if not account:
        return
    client = AvitoClient(account)
    for row in pending:
        avito_chat_id = row["avito_chat_id"]
        avito_msg_id = row["avito_message_id"]
        tg_chat_id = row["telegram_chat_id"]
        tg_msg_id = row["telegram_message_id"]
        try:
            msgs_resp = await client.get_messages(avito_chat_id, limit=100, offset=0)
            messages = getattr(msgs_resp, "messages", None) or []
            for m in messages:
                if getattr(m, "id", None) != avito_msg_id:
                    continue
                # Прочитано: is_read=True или указано время прочтения read (Unix)
                is_read = getattr(m, "is_read", False)
                read_ts = getattr(m, "read", None)
                if is_read or (read_ts is not None and read_ts > 0):
                    await db.mark_message_read(binding_id, avito_chat_id, avito_msg_id)
                    await bot.set_message_reaction(
                        chat_id=tg_chat_id,
                        message_id=tg_msg_id,
                        reaction=[ReactionTypeEmoji(emoji="💯")],
                    )
                    logger.info("Сообщение прочитано в Avito, реакция 💯: chat=%s msg=%s", avito_chat_id, avito_msg_id)
                break
        except Exception as e:
            logger.debug("read status %s: %s", avito_msg_id, e)
