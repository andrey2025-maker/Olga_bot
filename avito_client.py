"""
Обёртка над avito-api: загрузка учётных данных из БД, получение user_id, сохранение токенов.
"""
import logging
from typing import Any

import httpx
from avito_api.messenger import AsyncMessengerClient
from avito_api.messenger.models import Chat, Chats, Message, Messages
from avito_api.user import AsyncUserClient

import database as db

logger = logging.getLogger(__name__)

# Заглушка для чатов, где API вернул last_message: null
_EMPTY_LAST_MESSAGE = {
    "author_id": 0,
    "content": {},
    "created": 0,
    "direction": "in",
    "id": "",
    "type": "text",
}


async def _save_tokens(account_id: int, client: Any) -> None:
    """Сохраняет текущие токены клиента в БД (для следующего запуска)."""
    try:
        if client.access_token and client.token_expires_at:
            await db.update_account_tokens(
                account_id,
                client.access_token,
                client.refresh_token or "",
                client.token_expires_at,
            )
    except Exception as e:
        logger.exception("Не удалось сохранить токены: %s", e)


async def get_user_id(account: dict) -> int:
    """
    Возвращает avito user_id для аккаунта. Проверяет токен и при необходимости получает user_id из API.
    """
    client = AsyncUserClient(
        client_id=account["client_id"],
        client_secret=account["client_secret"],
        access_token=account.get("access_token") or None,
        refresh_token=account.get("refresh_token") or None,
        token_expires_at=account.get("token_expires_at") or None,
    )
    await client.get_token_async()
    await _save_tokens(account["id"], client)
    user_account = await client.get_account()
    user_id = user_account.id
    await db.set_account_avito_user_id(account["id"], user_id)
    return user_id


async def validate_credentials(client_id: str, client_secret: str) -> bool:
    """Проверяет валидность client_id/client_secret (получение токена и запрос self)."""
    try:
        client = AsyncUserClient(client_id=client_id, client_secret=client_secret)
        await client.get_token_async()
        await client.get_account()
        return True
    except Exception as e:
        logger.debug("Валидация учётных данных Avito не прошла: %s", e)
        return False


class AvitoClient:
    """
    Клиент для работы с API мессенджера Avito с сохранением токенов в БД.
    """

    def __init__(self, account: dict):
        self.account = account
        self._client: AsyncMessengerClient | None = None
        self._user_id: int | None = account.get("avito_user_id")

    def _get_client(self) -> AsyncMessengerClient:
        if self._client is None:
            self._client = AsyncMessengerClient(
                client_id=self.account["client_id"],
                client_secret=self.account["client_secret"],
                access_token=self.account.get("access_token") or None,
                refresh_token=self.account.get("refresh_token") or None,
                token_expires_at=self.account.get("token_expires_at") or None,
            )
        return self._client

    async def ensure_user_id(self) -> int:
        if self._user_id is not None:
            return self._user_id
        self._user_id = await get_user_id(self.account)
        self.account["avito_user_id"] = self._user_id
        return self._user_id

    async def get_chats(self, limit: int = 100, offset: int = 0) -> Chats:
        user_id = await self.ensure_user_id()
        client = self._get_client()
        await client._ensure_auth_async()
        url = f"https://api.avito.ru/messenger/v2/accounts/{user_id}/chats"
        params = {"unread_only": False, "limit": limit, "offset": offset}
        async with httpx.AsyncClient(timeout=30.0) as http:
            r = await http.get(
                url,
                headers={
                    "Authorization": f"Bearer {client.access_token}",
                    "User-Agent": getattr(client.config.api, "user_agent", "AvitoBot/1.0"),
                },
                params=params,
            )
            r.raise_for_status()
            data = r.json()
        for chat in data.get("chats") or []:
            if chat.get("last_message") is None:
                chat["last_message"] = _EMPTY_LAST_MESSAGE
            # API иногда возвращает неполный context.value (пустой url, нет полей) — убираем
            ctx = chat.get("context")
            if ctx and isinstance(ctx, dict):
                val = ctx.get("value")
                if isinstance(val, dict):
                    if not val.get("url") or not isinstance(val.get("images"), dict) or "price_string" not in val or "status_id" not in val or "user_id" not in val:
                        chat["context"] = None
        await _save_tokens(self.account["id"], client)
        return Chats(**data)

    async def get_chat(self, chat_id: str) -> Chat:
        user_id = await self.ensure_user_id()
        client = self._get_client()
        result = await client.get_chat(user_id=user_id, chat_id=chat_id)
        await _save_tokens(self.account["id"], client)
        return result

    async def get_messages(self, chat_id: str, limit: int = 100, offset: int = 0) -> Messages:
        user_id = await self.ensure_user_id()
        client = self._get_client()
        result = await client.get_messages(
            user_id=user_id, chat_id=chat_id, limit=limit, offset=offset
        )
        await _save_tokens(self.account["id"], client)
        return result

    async def send_message(self, chat_id: str, text: str) -> Message:
        user_id = await self.ensure_user_id()
        client = self._get_client()
        result = await client.send_message(user_id=user_id, chat_id=chat_id, text=text)
        await _save_tokens(self.account["id"], client)
        return result

    async def upload_image(self, image_bytes: bytes, filename: str = "image.jpg") -> str:
        """Загружает изображение и возвращает image_id для send_image_message."""
        user_id = await self.ensure_user_id()
        client = self._get_client()
        response = await client.upload_image(user_id=user_id, image_file=image_bytes)
        await _save_tokens(self.account["id"], client)
        # Ответ API: может быть {"uploaded": [{"id": "..."}]} или похожая структура
        if isinstance(response, dict):
            uploaded = response.get("uploaded") or response.get("images") or []
            if uploaded and isinstance(uploaded, list) and len(uploaded) > 0:
                first = uploaded[0]
                if isinstance(first, dict) and "id" in first:
                    return str(first["id"])
                if isinstance(first, str):
                    return first
            # иногда ключ сразу с id
            for key in ("id", "image_id"):
                if key in response and response[key]:
                    return str(response[key])
        raise ValueError(f"Не удалось извлечь image_id из ответа: {response}")

    async def send_image_message(self, chat_id: str, image_id: str) -> Message:
        user_id = await self.ensure_user_id()
        client = self._get_client()
        result = await client.send_image_message(
            user_id=user_id, chat_id=chat_id, image_id=image_id
        )
        await _save_tokens(self.account["id"], client)
        return result

    async def mark_chat_as_read(self, chat_id: str) -> None:
        user_id = await self.ensure_user_id()
        client = self._get_client()
        await client.mark_chat_as_read(user_id=user_id, chat_id=chat_id)
        await _save_tokens(self.account["id"], client)
