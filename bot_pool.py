"""Пул ботов: выбираем бота, в котором пользователь совершил действие.

У бота может быть несколько токенов (основной и зеркала). Уведомление
нужно отправлять через тот бот, где пользователь последний раз нажимал
кнопки: иначе Telegram вернёт ошибку «chat not found».
"""

from aiogram import BaseMiddleware, Bot

main_bot: Bot | None = None
_bots: dict[int, Bot] = {}


def register_bots(bots: list[Bot]) -> None:
    global main_bot
    if bots:
        main_bot = bots[0]
    _bots.clear()
    for target in bots:
        _bots[target.id] = target


def bot_by_id(bot_id: int | None) -> Bot | None:
    if bot_id:
        bot = _bots.get(int(bot_id))
        if bot:
            return bot
    return main_bot


async def bot_for_user(tg_id: int, default: Bot | None = None) -> Bot | None:
    """Бот, через который нужно писать пользователю."""
    from database import get_user

    user = await get_user(tg_id)
    bot = bot_by_id(getattr(user, "bot_id", None) if user else None)
    return bot or default or main_bot


class BotOriginMiddleware(BaseMiddleware):
    """Запоминает бота, из которого пришёл апдейт."""

    async def __call__(self, handler, event, data):
        from database import remember_user_bot

        user = getattr(event, "from_user", None)
        bot = data.get("bot")
        if user is not None and bot is not None:
            await remember_user_bot(user.id, bot.id)
        return await handler(event, data)
