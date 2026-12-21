import asyncio
import logging
import os
from dotenv import load_dotenv


from aiohttp import web

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
from aiogram.types import LinkPreviewOptions, MenuButtonDefault, MenuButtonWebApp, WebAppInfo

from database import init_db, get_settings, is_autonomous
from web_client import outbox_worker
from bot_pool import BotOriginMiddleware, register_bots
from i18n import TranslatingSession
from handlers_admin import router as admin_router
from handlers_user import router as user_router
from config import settings, get_mirror_tokens, BOT_META
from emoji import EmojiMiddleware, load_from_db as load_emoji
from workers import notification_worker

load_dotenv()   # ← подхватит .env, если он есть; на Render молча пропустит

# ========= ПЕРЕМЕННЫЕ ОКРУЖЕНИЯ =========
BOT_TOKEN = os.getenv("BOT_TOKEN")
PORT = int(os.getenv("PORT", 8080))                     # Render тоже подставляет сам

WEBHOOK_PATH = "/webhook"
# Публичный URL бота для Telegram webhook: BOT_WEBHOOK_URL или RENDER_EXTERNAL_URL.
_external_url = (settings.BOT_WEBHOOK_URL or settings.RENDER_EXTERNAL_URL).strip().rstrip("/")
if settings.BOT_WEBHOOK_URL and settings.BOT_WEBHOOK_URL.rstrip("/").endswith(WEBHOOK_PATH):
    WEBHOOK_URL = settings.BOT_WEBHOOK_URL.strip()
else:
    WEBHOOK_URL = f"{_external_url}{WEBHOOK_PATH}" if _external_url else None
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET")            # опционально: openssl rand -hex 32

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN не задан — добавь в переменные окружения")

# ========= ИНИЦИАЛИЗАЦИЯ =========
def _make_bot(token: str) -> Bot:
    b = Bot(
        token=token,
        session=TranslatingSession(),
        default=DefaultBotProperties(
            parse_mode=ParseMode.HTML,
            link_preview=LinkPreviewOptions(is_disabled=True),
        ),
    )
    b.session.middleware(EmojiMiddleware())
    return b


bot = _make_bot(BOT_TOKEN)
mirror_bots = [_make_bot(t) for t in get_mirror_tokens() if t != BOT_TOKEN]
all_bots = [bot, *mirror_bots]
register_bots(all_bots)

dp = Dispatcher()
dp.message.middleware(BotOriginMiddleware())
dp.callback_query.middleware(BotOriginMiddleware())

dp.include_router(admin_router)
dp.include_router(user_router)

# Сильные ссылки на фоновые задачи: иначе event loop может собрать их GC.
_bg_tasks: set[asyncio.Task] = set()


def _spawn(coro) -> None:
    task = asyncio.create_task(coro)
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)


# ========= STARTUP (срабатывает в обоих режимах) =========
async def on_startup(bot: Bot):
    logging.info("🗄 Подключаюсь к БД...")
    await init_db()
    logging.info("🗄 БД готова")

    # Кастомные эмодзи из БД (если включены).
    await load_emoji()

    # фоновая доставка outbox-событий на сайт (не блокирует запуск)
    _spawn(outbox_worker())

    # Фоновые уведомления: покупки, пополнения, сроки, устройства.
    _spawn(notification_worker(bot))

    # Кнопка меню (слева от поля ввода) открывает Telegram Mini App на всех ботах.
    # Мини-приложение не зависит от видимости веб-сайта, но в автономном
    # режиме отключается: там работает только сам бот.
    s = await get_settings()
    mini_app_enabled = bool(settings.miniapp_url) and not is_autonomous(s)
    for target_bot in all_bots:
        try:
            me = await target_bot.get_me()
            BOT_META[target_bot.id] = (me.first_name or "", me.username or "")
        except Exception as e:  # noqa: BLE001
            logging.warning(f"Не удалось получить get_me для бота {target_bot.id}: {e}")
        if mini_app_enabled:
            try:
                await target_bot.set_chat_menu_button(
                    menu_button=MenuButtonWebApp(
                        text="Приложение",
                        web_app=WebAppInfo(url=settings.miniapp_url),
                    )
                )
            except Exception as e:  # noqa: BLE001
                logging.warning(f"Не удалось установить кнопку Mini App: {e}")
        else:
            try:
                await target_bot.set_chat_menu_button(menu_button=MenuButtonDefault())
            except Exception as e:  # noqa: BLE001
                logging.warning(f"Не удалось убрать кнопку Mini App: {e}")
    logging.info(f"✅ Ботов в пуле: {len(all_bots)} (основной + {len(mirror_bots)} зеркал)")

    if WEBHOOK_URL:
        await bot.set_webhook(
            url=WEBHOOK_URL,
            allowed_updates=dp.resolve_used_update_types(),
            secret_token=WEBHOOK_SECRET,
            drop_pending_updates=True,
        )
        logging.info(f"✅ Webhook установлен: {WEBHOOK_URL}")
    else:
        for target_bot in all_bots:
            await target_bot.delete_webhook(drop_pending_updates=False)
        logging.info("✅ Режим polling")

    logging.info(f"🌍 PORT={PORT}, WEBHOOK_URL={WEBHOOK_URL}")


# ========= HEALTHCHECK =========
async def health(_: web.Request) -> web.Response:
    """Сюда пингует Render, и сюда же будешь стучаться cron'ом, чтобы бот не засыпал."""
    return web.Response(text="OK")


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )

    dp.startup.register(on_startup)

    if WEBHOOK_URL:
        # ===== RENDER: вебхук =====
        app = web.Application()

        SimpleRequestHandler(
            dispatcher=dp,
            bot=bot,
            secret_token=WEBHOOK_SECRET,
        ).register(app, path=WEBHOOK_PATH)

        setup_application(app, dp, bot=bot)
        app.router.add_get("/", health)

        web.run_app(app, host="0.0.0.0", port=PORT)
    else:
        # ===== ЛОКАЛЬНО: polling =====
        asyncio.run(dp.start_polling(*all_bots))