"""
Кастомные эмодзи из Telegram-пака.

Пак задаётся ссылкой вида https://t.me/addemoji/PackName. Бот не может
«подставить» картинки в кнопки, но может отправлять текст с HTML-тегами
<tg-emoji emoji-id="...">эмодзи</tg-emoji>. Это работает при parse_mode=HTML.

Включать пак разрешено только владельцу с Telegram Premium.
Сами кастомные эмодзи видны пользователям согласно правилам
Telegram (у кого нет Premium — увидят обычный эмодзи).

Важно: Telegram разрешает кастомные эмодзи не всем ботам (обычно нужен
username, купленный на Fragment). Если API отклонит разметку, middleware
тихо повторит отправку обычным текстом — функциональность бота не сломается.
"""

from __future__ import annotations

import html
import json
import logging
import re
from typing import Iterable

from aiogram import Bot
from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import TelegramMethod
from aiogram.types import MessageEntity, Sticker

from database import Settings, get_settings

log = logging.getLogger(__name__)

PACK_RE = re.compile(
    r"(?:https?://)?t\.me/(?:addemoji|addstickers)/([A-Za-z0-9_]+)", re.IGNORECASE
)
NAME_RE = re.compile(r"^[A-Za-z0-9_]{1,64}$")

# Кэш в памяти: middleware не должен ходить в БД на каждый запрос.
_enabled = False
_mapping: dict[str, str] = {}
_pack_name: str = ""


def parse_pack_name(raw: str) -> str | None:
    raw = (raw or "").strip()
    match = PACK_RE.search(raw)
    if match:
        return match.group(1)
    if NAME_RE.match(raw):
        return raw
    return None


def set_mapping(mapping: dict[str, str], *, enabled: bool | None = None, name: str = "") -> None:
    global _enabled, _mapping, _pack_name
    _mapping = {k: v for k, v in mapping.items() if k and v}
    if enabled is not None:
        _enabled = bool(enabled)
    if name:
        _pack_name = name


def clear_mapping() -> None:
    global _enabled, _mapping, _pack_name
    _enabled = False
    _mapping = {}
    _pack_name = ""


def status() -> tuple[bool, int, str]:
    return _enabled, len(_mapping), _pack_name


async def load_from_db() -> None:
    try:
        s = await get_settings()
        mapping = json.loads(s.emoji_map) if s and s.emoji_map else {}
        set_mapping(
            mapping if isinstance(mapping, dict) else {},
            enabled=bool(s.emoji_enabled) if s else False,
            name=(s.emoji_pack_name if s else "") or "",
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("emoji cache load failed: %s", exc)


async def fetch_pack(bot: Bot, name: str) -> dict[str, str]:
    """Получает карту «эмодзи → custom_emoji_id» из пака."""
    sticker_set = await bot.get_sticker_set(name)
    mapping: dict[str, str] = {}
    for sticker in sticker_set.stickers:
        emoji = getattr(sticker, "emoji", None)
        custom_id = getattr(sticker, "custom_emoji_id", None)
        if emoji and custom_id:
            mapping[emoji] = custom_id
    return mapping


def _transform_fragment(fragment: str) -> str:
    if not _mapping:
        return fragment
    # Не трогаем уже готовые tg-emoji и HTML-теги.
    if "<tg-emoji" in fragment:
        return fragment
    for emoji in sorted(_mapping, key=len, reverse=True):
        if emoji in fragment:
            custom_id = html.escape(_mapping[emoji], quote=True)
            escaped = html.escape(emoji)
            fragment = fragment.replace(
                emoji, f'<tg-emoji emoji-id="{custom_id}">{escaped}</tg-emoji>'
            )
    return fragment


def apply(text: str | None) -> str | None:
    if not _enabled or not _mapping or not text:
        return text
    # Код/преформат не трогаем: там эмодзи должны остаться текстом.
    parts = re.split(r"(<code>.*?</code>|<pre>.*?</pre>)", text, flags=re.DOTALL | re.IGNORECASE)
    out = []
    for index, part in enumerate(parts):
        if index % 2 == 1:
            out.append(part)
        else:
            out.append(_transform_fragment(part))
    return "".join(out)


class EmojiMiddleware(BaseRequestMiddleware):
    """Подменяет эмодзи в text/caption исходящих сообщений."""

    async def __call__(self, make_request, bot: Bot, method: TelegramMethod):
        originals: dict[str, str] = {}
        if _enabled:
            parse_mode = getattr(method, "parse_mode", None)
            # В aiogram по умолчанию приходит Default("parse_mode") — разворачиваем.
            try:
                from aiogram.client.default import Default
                if isinstance(parse_mode, Default):
                    parse_mode = bot.default[parse_mode.name]
            except Exception:
                pass
            if str(parse_mode).upper() == "HTML":
                for attr in ("text", "caption"):
                    value = getattr(method, attr, None)
                    if isinstance(value, str):
                        originals[attr] = value
                        setattr(method, attr, apply(value))

        try:
            return await make_request(bot, method)
        except TelegramBadRequest as exc:
            # Telegram может запретить кастомные эмодзи конкретному боту
            # (например, без купленного username на Fragment). Тогда сообщение
            # важнее эмодзи: повторяем отправку обычным текстом.
            if originals and "emoji" in str(exc).lower():
                for attr, value in originals.items():
                    setattr(method, attr, value)
                return await make_request(bot, method)
            raise
