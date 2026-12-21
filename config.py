from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    bot_token: str
    mirror_bot_tokens: str = ""
    admin_ids: str = ""
    database_url: str = "sqlite+aiosqlite:///./bot.db"

    # Публичные адреса задаются только через env (без локальных и жёстких fallback).
    # Адрес API сайта, куда бот отправляет внутренние вебхуки.
    web_api_url: str
    # Публичный URL сайта (замена зашитого https://ravaconnect.space).
    # Пусто — используется web_app_url или web_api_url.
    site_url: str = ""
    # Публичный HTTPS URL для кнопок в Telegram, return URL после оплаты.
    web_app_url: str = ""
    # Публичный URL Telegram Mini App (SvelteKit). Пусто — кнопка не показывается.
    miniapp_url: str = ""
    telegram_auth_secret: str = ""
    bot_username: str = "RAVACONNECT_bot"  # для реферальных deep-link'ов

    # Публичный URL бота для Telegram webhook (Render задаёт RENDER_EXTERNAL_URL сам).
    RENDER_EXTERNAL_URL: str = ""
    BOT_WEBHOOK_URL: str = ""

    # Platega API credentials (URL берётся только из env).
    PLATEGA_API_URL: str = ""
    PLATEGA_SANDBOX_URL: str = ""
    PLATEGA_MERCHANT_ID: str = ""
    PLATEGA_SECRET_KEY: str = ""
    PLATEGA_USE_SANDBOX: bool = False  # true для разработки без реальных ключей
    PLATEGA_WEBHOOK_URL: str = ""

    # Rollypay API credentials (https://rollypay.io/api/v1/payments).
    ROLLYPAY_API_URL: str = ""
    ROLLYPAY_SANDBOX_URL: str = ""
    # UUID кассы (terminal_id, необязателен при аутентификации по API-ключу).
    ROLLYPAY_MERCHANT_ID: str = ""
    # API-ключ кассы (api_key, заголовок X-API-Key).
    ROLLYPAY_SECRET_KEY: str = ""
    # signing_secret для проверки подписи вебхуков (X-Signature).
    ROLLYPAY_WEBHOOK_SECRET: str = ""
    ROLLYPAY_USE_SANDBOX: bool = False
    ROLLYPAY_WEBHOOK_URL: str = ""
    ROLLYPAY_RETURN_URL: str = ""
    ROLLYPAY_METHODS: str = "sbp,card"

    # Общие настройки платежей.
    PAYMENT_MAX_TRANSACTION_RUB: float = 10000.0
    # Отдельный лимит Rollypay, ₽. 0 — использовать PAYMENT_MAX_TRANSACTION_RUB.
    ROLLYPAY_MAX_TRANSACTION_RUB: float = 0.0
    PAYMENT_METHODS_URL: str = ""

    # Webhook secret for bot-web communication — ОБЯЗАТЕЛЬНО задать в .env
    WEBHOOK_SECRET: str = ""
    # Полный URL внутреннего вебхука «бот → сайт» о созданном платеже.
    # Пусто — берётся {WEB_API_URL}/api/webhooks/platega.
    WEB_PAYMENT_WEBHOOK_URL: str = ""


settings = Settings()


def get_admin_ids() -> list[int]:
    if not settings.admin_ids:
        return []
    return [int(x.strip()) for x in settings.admin_ids.split(",") if x.strip()]

def get_mirror_tokens() -> list[str]:
    if not settings.mirror_bot_tokens:
        return []
    return [x.strip() for x in settings.mirror_bot_tokens.split(",") if x.strip()]

def platega_configured() -> bool:
    """Подключены ли ключи Platega (без них оплата невозможна)."""
    return bool(settings.PLATEGA_MERCHANT_ID and settings.PLATEGA_SECRET_KEY)


def rollypay_configured() -> bool:
    """Подключены ли ключи Rollypay (API-ключ, секрет подписи и URL API)."""
    return bool(
        settings.ROLLYPAY_SECRET_KEY
        and settings.ROLLYPAY_WEBHOOK_SECRET
        and settings.ROLLYPAY_API_URL
    )

# Кэш публичных данных ботов (имя, username) для динамического бренда.
BOT_META: dict[int, tuple[str, str]] = {}
