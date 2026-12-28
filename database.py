import logging
from collections import Counter
from datetime import datetime, timedelta, timezone
import json

from sqlalchemy import (
    BigInteger, Boolean, DateTime, Integer, Numeric, String, Text,
    and_, func, inspect as sa_inspect, or_, select, text, update,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from config import settings

log = logging.getLogger(__name__)

engine = create_async_engine(settings.database_url, pool_pre_ping=True)
SessionMaker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


# ========= НАСТРОЙКИ БОТА (строка id=1) =========
class Settings(Base):
    __tablename__ = "settings"

    id: Mapped[int] = mapped_column(primary_key=True, default=1)
    bot_name: Mapped[str] = mapped_column(String(64), default="RAVACONNECT")
    bot_tagline: Mapped[str] = mapped_column(String(256), default="Защитник ваших интернет-прав")
    locations: Mapped[str] = mapped_column(
        Text, default="⚡ Быстрый | АВТО\n🌍 Остальные | АВТО\n📱 Смарт-канал | АВТО"
    )
    main_menu_photo_id: Mapped[str | None] = mapped_column(String(256), nullable=True)
    balance: Mapped[float] = mapped_column(Numeric(10, 2), default=0)

    # контакты
    channel_url: Mapped[str] = mapped_column(String(256), default="")     # канал новостей
    support_url: Mapped[str] = mapped_column(String(256), default="")     # техподдержка
    logs_channel: Mapped[str] = mapped_column(String(64), default="")     # канал уведомлений
    timezone_offset: Mapped[str] = mapped_column(String(16), default="UTC+03:00")

    # пробная подписка
    trial_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    trial_days: Mapped[int] = mapped_column(default=3)

    # тумблеры фич
    roulette_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    gifts_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    own_vpn_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    marketing_enabled: Mapped[bool] = mapped_column(Boolean, default=False)

    # платёжные шлюзы (переключаются в админке; активен, если флаг и ключи в env)
    platega_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    rollypay_enabled: Mapped[bool] = mapped_column(Boolean, default=False)

    # доп. устройство
    device_price_month: Mapped[float] = mapped_column(Numeric(10, 2), default=25)  # при покупке/продлении
    device_price_day: Mapped[float] = mapped_column(Numeric(10, 2), default=1)     # добавление к активной

    # режим работы: hybrid | assistant | autonomous
    bot_mode: Mapped[str] = mapped_column(String(16), default="hybrid")

    # Отображение веб-сайта клиентам. Если выключено — бот нигде не
    # показывает ссылки и упоминания сайта. Мини-приложение при этом
    # продолжает работать и остаётся основным интерфейсом бота.
    site_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    site_url: Mapped[str] = mapped_column(String(256), default="")

    # Свой пак кастомных эмодзи (Telegram Premium / custom emoji).
    emoji_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    emoji_pack_url: Mapped[str] = mapped_column(String(256), default="")
    emoji_pack_name: Mapped[str] = mapped_column(String(128), default="")
    emoji_map: Mapped[str | None] = mapped_column(Text, nullable=True)

    # С какого момента фоновый воркер шлёт уведомления. Ставится при первом
    # запуске, чтобы не разослать логи по всей старой базе.
    notifications_since: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


# ========= ТАРИФЫ (теперь в БД — цены правятся из админки) =========
class Plan(Base):
    __tablename__ = "plans"

    key: Mapped[str] = mapped_column(String(8), primary_key=True)   # "1d", "1m", "12m"...
    name: Mapped[str] = mapped_column(String(32))
    days: Mapped[int]
    price: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort: Mapped[int] = mapped_column(default=0)


# минимальные цены — константы, админ не может поставить ниже
MIN_PRICES = {"1m": 250, "3m": 650, "6m": 1150, "12m": 2000}

# Лимит одной транзакции (PAYMENT_MAX_TRANSACTION_RUB из env, по умолчанию 10 000 ₽).
MAX_TRANSACTION_RUB = float(settings.PAYMENT_MAX_TRANSACTION_RUB or 10_000.0)


class PaymentUnavailable(RuntimeError):
    """Платёжный провайдер не подключён или временно недоступен."""


def platega_configured() -> bool:
    """Подключены ли ключи Platega (без них оплата невозможна)."""
    from payments.platega import PlategaProvider

    return PlategaProvider().configured()


def rollypay_configured() -> bool:
    """Подключены ли ключи Rollypay."""
    from payments.rollypay import RollypayProvider

    return RollypayProvider().configured()

DEFAULT_PLANS = [
    ("1d",  "1 день",    1,   49.0,   0, False),  # приз рулетки, не продаётся
    ("3d",  "3 дня",     3,   99.0,   1, False),  # триал новичкам, не продаётся
    ("1m",  "1 месяц",   30,  250.0,  2, True),
    ("3m",  "3 месяца",  90,  650.0,  3, True),
    ("6m",  "6 месяцев", 180, 1250.0, 4, True),
    ("12m", "1 год",     365, 2500.0, 5, True),
]


# ========= ТАРИФЫ МИНИ-ПРИЛОЖЕНИЯ (правятся из админки) =========
class MiniappTariff(Base):
    __tablename__ = "miniapp_tariffs"

    key: Mapped[str] = mapped_column(String(16), primary_key=True)  # LITE/BASIC/PRO/ULTRA/CUSTOM
    name: Mapped[str] = mapped_column(String(32))
    monthly_price: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    base_gb: Mapped[int | None] = mapped_column(Integer, nullable=True)  # None — безлимит
    lte_gb: Mapped[int | None] = mapped_column(Integer, nullable=True)   # None — без LTE
    devices: Mapped[int] = mapped_column(Integer, default=1)
    servers: Mapped[int] = mapped_column(Integer, default=1)
    bonus: Mapped[str | None] = mapped_column(String(64), nullable=True)
    image: Mapped[str] = mapped_column(String(128), default="")
    # CUSTOM: доплата за каждое устройство сверх первого
    device_price: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    # CUSTOM: ползунки трафика/LTE — JSON-массив [{label, gb, add}]
    traffic_steps: Mapped[str | None] = mapped_column(Text, nullable=True)
    lte_steps: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort: Mapped[int] = mapped_column(Integer, default=0)


_DEFAULT_TRAFFIC_STEPS = [
    {"label": "50", "gb": 50, "add": 0},
    {"label": "100", "gb": 100, "add": 50},
    {"label": "250", "gb": 250, "add": 135},
    {"label": "500", "gb": 500, "add": 235},
    {"label": "1 ТБ", "gb": 1024, "add": 345},
    {"label": "∞", "gb": None, "add": 480},
]
_DEFAULT_LTE_STEPS = [
    {"label": "0", "gb": 0, "add": 0},
    {"label": "10", "gb": 10, "add": 45},
    {"label": "25", "gb": 25, "add": 105},
    {"label": "50", "gb": 50, "add": 180},
    {"label": "75", "gb": 75, "add": 255},
    {"label": "100", "gb": 100, "add": 315},
    {"label": "150", "gb": 150, "add": 475},
    {"label": "200", "gb": 200, "add": 630},
]

DEFAULT_MINIAPP_TARIFFS = [
    {
        "key": "LITE", "name": "LITE", "monthly_price": 10.0,
        "base_gb": 55, "lte_gb": None, "devices": 1, "servers": 1,
        "bonus": None, "image": "/tariffs/lite.png", "device_price": 0,
        "traffic_steps": None, "lte_steps": None, "is_active": True, "sort": 0,
    },
    {
        "key": "BASIC", "name": "BASIC", "monthly_price": 199.0,
        "base_gb": 250, "lte_gb": 25, "devices": 2, "servers": 9,
        "bonus": None, "image": "/tariffs/basic.png", "device_price": 0,
        "traffic_steps": None, "lte_steps": None, "is_active": True, "sort": 1,
    },
    {
        "key": "PRO", "name": "PRO", "monthly_price": 249.0,
        "base_gb": 500, "lte_gb": 50, "devices": 4, "servers": 9,
        "bonus": None, "image": "/tariffs/pro.png", "device_price": 0,
        "traffic_steps": None, "lte_steps": None, "is_active": True, "sort": 2,
    },
    {
        "key": "ULTRA", "name": "ULTRA", "monthly_price": 299.0,
        "base_gb": None, "lte_gb": 75, "devices": 6, "servers": 9,
        "bonus": "+ бонусные", "image": "/tariffs/ultra.png", "device_price": 0,
        "traffic_steps": None, "lte_steps": None, "is_active": True, "sort": 3,
    },
    {
        "key": "CUSTOM", "name": "CUSTOM", "monthly_price": 199.0,
        "base_gb": None, "lte_gb": None, "devices": 10, "servers": 9,
        "bonus": None, "image": "/tariffs/custom.png", "device_price": 10.0,
        "traffic_steps": json.dumps(_DEFAULT_TRAFFIC_STEPS, ensure_ascii=False),
        "lte_steps": json.dumps(_DEFAULT_LTE_STEPS, ensure_ascii=False),
        "is_active": True, "sort": 4,
    },
]


# ========= ПРОМОКОДЫ =========
class PromoCode(Base):
    __tablename__ = "promo_codes"

    code: Mapped[str] = mapped_column(String(32), primary_key=True)
    # unlimited — безлимитный трафик; percent/fixed — скидка (на будущее)
    kind: Mapped[str] = mapped_column(String(16), default="unlimited")
    value: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    plan_keys: Mapped[str | None] = mapped_column(String(64), nullable=True)  # CSV, None — все
    max_uses: Mapped[int] = mapped_column(Integer, default=0)  # 0 — без лимита
    used_count: Mapped[int] = mapped_column(Integer, default=0)
    per_user_limit: Mapped[int] = mapped_column(Integer, default=1)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class PromoRedemption(Base):
    __tablename__ = "promo_redemptions"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(32), index=True)
    user_id: Mapped[int] = mapped_column(BigInteger, index=True)
    order_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending | paid | failed
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


# ========= ПОЛЬЗОВАТЕЛИ =========
class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)  # tg_id
    username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_banned: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), index=True)
    last_active: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    # рефералы: кто пригласил (tg_id пригласившего) и локальное зеркало
    # партнёрского баланса (источник истины — сайт, кэш — для чата и
    # покупок в автономном режиме)
    invited_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, index=True)
    referral_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    referral_balance: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    referral_spent: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    # собственный кошелёк: пополняется через Platega, тратится на подписки
    wallet_balance: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    # бот, в котором пользователь последний раз совершал действие:
    # уведомления шлём именно через него
    bot_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # язык интерфейса клиента: ru | en
    lang: Mapped[str] = mapped_column(String(2), default="ru")


# ========= OUTBOX: события для сайта при недоступности =========
class OutboxEvent(Base):
    __tablename__ = "outbox_events"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)  # eventId
    kind: Mapped[str] = mapped_column(String(32))  # referral_attach | referral_reward | referral_spend
    payload_json: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)


# ========= ПОДПИСКИ / ПЛАТЕЖИ =========
class Subscription(Base):
    __tablename__ = "subscriptions"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, index=True)
    plan: Mapped[str] = mapped_column(String(8))  # -> Plan.key
    status: Mapped[str] = mapped_column(String(16), default="active")  # active | expired | cancelled
    devices: Mapped[int] = mapped_column(Integer, default=3)  # лимит устройств (HWID)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    started_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)


class Payment(Base):
    __tablename__ = "payments"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, index=True)
    amount: Mapped[float] = mapped_column(Numeric(10, 2))
    kind: Mapped[str] = mapped_column(String(16))  # "subscription" | "topup"
    order_id: Mapped[str] = mapped_column(String(36), nullable=True)
    provider: Mapped[str] = mapped_column(
        String(16), default="platega", server_default="platega", index=True
    )  # platega | rollypay
    platega_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    rollypay_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    payment_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending | paid | failed
    meta: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON: plan_key, etc.
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), index=True)


# ========= УВЕДОМЛЕНИЯ / ФОНОВЫЕ ПРОВЕРКИ =========
class NotificationLog(Base):
    """Идемпотентность фоновых уведомлений: один ключ — одно сообщение."""

    __tablename__ = "notification_log"

    key: Mapped[str] = mapped_column(String(160), primary_key=True)
    kind: Mapped[str] = mapped_column(String(32), default="")
    user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class DeviceSnapshot(Base):
    """Последний известный список HWID-устройств из Remnawave."""

    __tablename__ = "device_snapshots"

    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    devices_json: Mapped[str] = mapped_column(Text, default="[]")
    device_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    checked_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())



def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ========= МИГРАЦИИ (create_all не умеет добавлять колонки) =========
def _add_missing_columns(sync_conn):
    insp = sa_inspect(sync_conn)

    ucols = {c["name"] for c in insp.get_columns("users")}
    if "is_banned" not in ucols:
        sync_conn.execute(text(
            "ALTER TABLE users ADD COLUMN is_banned Boolean NOT NULL DEFAULT False"
        ))
    users_new = {
        "invited_by": "BIGINT NULL",
        "referral_code": "VARCHAR(32) NULL",
        "referral_balance": "Numeric(10,2) NOT NULL DEFAULT 0",
        "referral_spent": "Numeric(10,2) NOT NULL DEFAULT 0",
        "wallet_balance": "Numeric(10,2) NOT NULL DEFAULT 0",
        "bot_id": "BIGINT NULL",
        "lang": "VARCHAR(2) NOT NULL DEFAULT 'ru'",
    }
    for name, ddl in users_new.items():
        if name not in ucols:
            sync_conn.execute(text(f"ALTER TABLE users ADD COLUMN {name} {ddl}"))

    scols = {c["name"] for c in insp.get_columns("settings")}
    settings_new = {
        "balance": "Numeric(10,2) NOT NULL DEFAULT 0",
        "channel_url": "VARCHAR(256) NOT NULL DEFAULT ''",
        "support_url": "VARCHAR(256) NOT NULL DEFAULT ''",
        "logs_channel": "VARCHAR(64) NOT NULL DEFAULT ''",
        "timezone_offset": "VARCHAR(16) NOT NULL DEFAULT 'UTC+03:00'",
        "trial_enabled": "Boolean NOT NULL DEFAULT True",
        "trial_days": "INTEGER NOT NULL DEFAULT 3",
        "roulette_enabled": "Boolean NOT NULL DEFAULT True",
        "gifts_enabled": "Boolean NOT NULL DEFAULT False",
        "own_vpn_enabled": "Boolean NOT NULL DEFAULT True",
        "marketing_enabled": "Boolean NOT NULL DEFAULT False",
        "platega_enabled": "Boolean NOT NULL DEFAULT True",
        "rollypay_enabled": "Boolean NOT NULL DEFAULT False",
        "device_price_month": "Numeric(10,2) NOT NULL DEFAULT 25",
        "device_price_day": "Numeric(10,2) NOT NULL DEFAULT 1",
        "bot_mode": "VARCHAR(16) NOT NULL DEFAULT 'hybrid'",
        "site_enabled": "Boolean NOT NULL DEFAULT True",
        "site_url": "VARCHAR(256) NOT NULL DEFAULT ''",
        "emoji_enabled": "Boolean NOT NULL DEFAULT False",
        "emoji_pack_url": "VARCHAR(256) NOT NULL DEFAULT ''",
        "emoji_pack_name": "VARCHAR(128) NOT NULL DEFAULT ''",
        "emoji_map": "TEXT NULL",
        "notifications_since": "TIMESTAMP NULL",
    }
    for name, ddl in settings_new.items():
        if name not in scols:
            sync_conn.execute(text(f"ALTER TABLE settings ADD COLUMN {name} {ddl}"))

    # === payments table ===
    pcols = {c["name"] for c in insp.get_columns("payments")}
    payments_new = {
        "order_id": "VARCHAR(36) NULL",
        "provider": "VARCHAR(16) NOT NULL DEFAULT 'platega'",
        "platega_id": "VARCHAR(36) NULL",
        "rollypay_id": "VARCHAR(64) NULL",
        "payment_url": "TEXT NULL",
        "status": "VARCHAR(16) NOT NULL DEFAULT 'pending'",
        "meta": "TEXT NULL",
    }
    for name, ddl in payments_new.items():
        if name not in pcols:
            sync_conn.execute(text(f"ALTER TABLE payments ADD COLUMN {name} {ddl}"))
    sync_conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_payments_provider ON payments(provider)"
    ))
    sync_conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_payments_rollypay_id ON payments(rollypay_id)"
    ))

    # === subscriptions table ===
    scols = {c["name"] for c in insp.get_columns("subscriptions")}
    subs_new = {
        "status": "VARCHAR(16) NOT NULL DEFAULT 'active'",
        "started_at": "TIMESTAMP NOT NULL DEFAULT NOW()",
        "devices": "INTEGER NOT NULL DEFAULT 3",
    }
    for name, ddl in subs_new.items():
        if name not in scols:
            sync_conn.execute(text(f"ALTER TABLE subscriptions ADD COLUMN {name} {ddl}"))


async def init_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_add_missing_columns)

    async with SessionMaker() as session:
        if not await session.get(Settings, 1):
            session.add(Settings(id=1))
        # сидируем тарифы при первом запуске
        for key, name, days, price, sort, active in DEFAULT_PLANS:
            p = await session.get(Plan, key)
            if not p:
                session.add(Plan(key=key, name=name, days=days, price=price, sort=sort, is_active=active))
            else:
                p.is_active = active  # пока нет UI для активности — держим в синхроне
        # тарифы мини-приложения: создаём при первом запуске, цены не перетираем
        for data in DEFAULT_MINIAPP_TARIFFS:
            if not await session.get(MiniappTariff, data["key"]):
                session.add(MiniappTariff(**data))
        # Точка отсчёта фоновых уведомлений: не спамим по старой базе.
        # Небольшой запас назад — чтобы не потерять события, записанные
        # в ту же секунду, что и первый запуск.
        s = await session.get(Settings, 1)
        if s and not s.notifications_since:
            s.notifications_since = _utcnow() - timedelta(minutes=1)
        await session.commit()


async def get_settings() -> Settings:
    async with SessionMaker() as session:
        return await session.get(Settings, 1)


def is_autonomous(s: Settings | None) -> bool:
    """Бот полностью автономен: сайт и его API не используются."""
    return bool(s) and getattr(s, "bot_mode", "hybrid") == "autonomous"


async def get_plans() -> list[Plan]:
    async with SessionMaker() as session:
        return (await session.scalars(
            select(Plan).where(Plan.is_active == True).order_by(Plan.sort)  # noqa: E712
        )).all()


async def get_plan(key: str) -> Plan | None:
    async with SessionMaker() as session:
        return await session.get(Plan, key)


# ========= ТАРИФЫ МИНИ-ПРИЛОЖЕНИЯ =========
async def get_miniapp_tariffs(only_active: bool = False) -> list[MiniappTariff]:
    async with SessionMaker() as session:
        stmt = select(MiniappTariff).order_by(MiniappTariff.sort)
        if only_active:
            stmt = stmt.where(MiniappTariff.is_active == True)  # noqa: E712
        return list((await session.scalars(stmt)).all())


async def get_miniapp_tariff(key: str) -> MiniappTariff | None:
    async with SessionMaker() as session:
        return await session.get(MiniappTariff, key)


async def update_miniapp_tariff(key: str, **fields) -> MiniappTariff | None:
    async with SessionMaker() as session:
        tariff = await session.get(MiniappTariff, key)
        if not tariff:
            return None
        for name, value in fields.items():
            if hasattr(tariff, name):
                setattr(tariff, name, value)
        await session.commit()
        return tariff


# ========= ПРОМОКОДЫ =========
def normalize_promo(code: str | None) -> str:
    return (code or "").strip().upper()


async def get_promo(code: str) -> PromoCode | None:
    async with SessionMaker() as session:
        return await session.get(PromoCode, normalize_promo(code))


async def list_promos(limit: int = 30) -> list[PromoCode]:
    async with SessionMaker() as session:
        return list(
            (await session.scalars(
                select(PromoCode).order_by(PromoCode.created_at.desc()).limit(limit)
            )).all()
        )


async def save_promo(
    code: str,
    *,
    kind: str = "unlimited",
    value: float = 0,
    plan_keys: str | None = None,
    max_uses: int = 0,
    per_user_limit: int = 1,
    expires_at: datetime | None = None,
) -> PromoCode:
    normalized = normalize_promo(code)
    async with SessionMaker() as session:
        promo = await session.get(PromoCode, normalized)
        if not promo:
            promo = PromoCode(code=normalized, used_count=0)
            session.add(promo)
        promo.kind = kind
        promo.value = value
        promo.plan_keys = plan_keys
        promo.max_uses = max_uses
        promo.per_user_limit = per_user_limit
        promo.expires_at = expires_at
        promo.is_active = True
        await session.commit()
        return promo


async def toggle_promo(code: str) -> bool | None:
    async with SessionMaker() as session:
        promo = await session.get(PromoCode, normalize_promo(code))
        if not promo:
            return None
        promo.is_active = not promo.is_active
        await session.commit()
        return promo.is_active


async def delete_promo(code: str) -> bool:
    async with SessionMaker() as session:
        promo = await session.get(PromoCode, normalize_promo(code))
        if not promo:
            return False
        await session.delete(promo)
        await session.commit()
        return True


async def set_promo_plan_filter(code: str, plan_keys: str | None) -> None:
    async with SessionMaker() as session:
        promo = await session.get(PromoCode, normalize_promo(code))
        if promo:
            promo.plan_keys = plan_keys
            await session.commit()


def promo_plan_label(plan_keys: str | None) -> str:
    if not plan_keys:
        return "все тарифы"
    return ", ".join(k.strip() for k in plan_keys.split(",") if k.strip())


async def validate_promo(
    code: str | None, tg_id: int, plan_key: str
) -> tuple[PromoCode | None, str | None]:
    """Проверяет промокод без списания. (promo, None) или (None, причина)."""
    normalized = normalize_promo(code)
    if not normalized:
        return None, "Пустой промокод"

    async with SessionMaker() as session:
        promo = await session.get(PromoCode, normalized)
        if not promo or not promo.is_active:
            return None, "Промокод не найден или отключён"

        now = _utcnow()
        if promo.expires_at and promo.expires_at < now:
            return None, "Срок действия промокода истёк"
        if promo.max_uses and (promo.used_count or 0) >= promo.max_uses:
            return None, "Промокод больше не действует"

        if promo.plan_keys:
            allowed = {k.strip() for k in promo.plan_keys.split(",") if k.strip()}
            if plan_key not in allowed:
                return None, "Промокод не действует для этого тарифа"

        if promo.per_user_limit and promo.per_user_limit > 0:
            cutoff = now - timedelta(hours=1)
            used = await session.scalar(
                select(func.count()).select_from(PromoRedemption).where(
                    PromoRedemption.code == normalized,
                    PromoRedemption.user_id == tg_id,
                    or_(
                        PromoRedemption.status == "paid",
                        and_(
                            PromoRedemption.status == "pending",
                            PromoRedemption.created_at > cutoff,
                        ),
                    ),
                )
            ) or 0
            if used >= promo.per_user_limit:
                return None, "Вы уже использовали этот промокод"

        return promo, None


async def reserve_promo(code: str, tg_id: int, order_id: str) -> bool:
    """Атомарно резервирует использование промокода под заказ."""
    normalized = normalize_promo(code)
    async with SessionMaker() as session:
        promo = await session.get(PromoCode, normalized, with_for_update=True)
        if not promo or not promo.is_active:
            return False
        now = _utcnow()
        if promo.expires_at and promo.expires_at < now:
            return False
        if promo.max_uses and (promo.used_count or 0) >= promo.max_uses:
            return False
        if promo.per_user_limit and promo.per_user_limit > 0:
            cutoff = now - timedelta(hours=1)
            used = await session.scalar(
                select(func.count()).select_from(PromoRedemption).where(
                    PromoRedemption.code == normalized,
                    PromoRedemption.user_id == tg_id,
                    or_(
                        PromoRedemption.status == "paid",
                        and_(
                            PromoRedemption.status == "pending",
                            PromoRedemption.created_at > cutoff,
                        ),
                    ),
                )
            ) or 0
            if used >= promo.per_user_limit:
                return False

        session.add(
            PromoRedemption(
                code=normalized, user_id=tg_id, order_id=order_id, status="pending"
            )
        )
        promo.used_count = (promo.used_count or 0) + 1
        await session.commit()
        return True


async def set_promo_redemption(order_id: str, status: str) -> None:
    """pending → paid (оплачен) или failed (отменён/не создался)."""
    if not order_id:
        return
    async with SessionMaker() as session:
        redemption = (
            await session.scalars(
                select(PromoRedemption).where(PromoRedemption.order_id == order_id)
            )
        ).first()
        if not redemption or redemption.status == status:
            return
        previous = redemption.status
        redemption.status = status
        if status == "failed" and previous != "failed":
            promo = await session.get(PromoCode, redemption.code)
            if promo and (promo.used_count or 0) > 0:
                promo.used_count -= 1
        await session.commit()


async def sync_promo_redemptions(stale_after_hours: int = 24) -> None:
    """Досинхронизирует резервы промокодов со статусами платежей.

    Оплаченный платёж подтверждает использование, неудачный/отменённый —
    освобождает резерв. Зависшие резервы без оплаты старше указанного срока
    тоже освобождаются, чтобы не блокировать лимит промокода.
    """
    now = _utcnow()
    cutoff = now - timedelta(hours=stale_after_hours) if stale_after_hours > 0 else None
    async with SessionMaker() as session:
        rows = (
            await session.execute(
                select(PromoRedemption, Payment.status)
                .outerjoin(Payment, Payment.order_id == PromoRedemption.order_id)
                .where(PromoRedemption.status == "pending")
            )
        ).all()
        changed = False
        for redemption, pay_status in rows:
            new_status: str | None = None
            if pay_status == "paid":
                new_status = "paid"
            elif pay_status in ("failed", "cancelled"):
                new_status = "failed"
            elif cutoff and redemption.created_at and redemption.created_at < cutoff:
                new_status = "failed"
            if not new_status:
                continue
            if new_status == "failed":
                promo = await session.get(PromoCode, redemption.code)
                if promo and (promo.used_count or 0) > 0:
                    promo.used_count -= 1
            redemption.status = new_status
            changed = True
        if changed:
            await session.commit()


async def get_promo_stats() -> dict:
    """Сводная статистика по промокодам и их использованиям."""
    async with SessionMaker() as session:
        promos = list(
            (await session.scalars(
                select(PromoCode).order_by(PromoCode.created_at.desc())
            )).all()
        )
        redemptions = (
            await session.execute(
                select(
                    PromoRedemption.code,
                    PromoRedemption.status,
                    func.count(),
                    func.count(func.distinct(PromoRedemption.user_id)),
                    func.max(PromoRedemption.created_at),
                ).group_by(PromoRedemption.code, PromoRedemption.status)
            )
        ).all()
        revenue_rows = (
            await session.execute(
                select(
                    PromoRedemption.code,
                    func.coalesce(func.sum(Payment.amount), 0),
                )
                .join(Payment, Payment.order_id == PromoRedemption.order_id)
                .where(
                    PromoRedemption.status == "paid",
                    Payment.status == "paid",
                )
                .group_by(PromoRedemption.code)
            )
        ).all()
        unique_users = await session.scalar(
            select(func.count(func.distinct(PromoRedemption.user_id))).where(
                PromoRedemption.status == "paid"
            )
        ) or 0

    by_code: dict[str, dict] = {}
    total = {"paid": 0, "pending": 0, "failed": 0}
    for code, status, count, users, last_at in redemptions:
        entry = by_code.setdefault(
            code,
            {
                "paid": 0, "pending": 0, "failed": 0,
                "unique_users": 0, "last_used_at": None,
            },
        )
        count = int(count or 0)
        if status in ("paid", "pending", "failed"):
            entry[status] += count
            total[status] += count
        if status == "paid":
            entry["unique_users"] = int(users or 0)
            entry["last_used_at"] = last_at
    revenue_by_code = {code: float(value or 0) for code, value in revenue_rows}

    promo_items = []
    for p in promos:
        agg = by_code.get(
            p.code,
            {
                "paid": 0, "pending": 0, "failed": 0,
                "unique_users": 0, "last_used_at": None,
            },
        )
        promo_items.append(
            {
                "code": p.code,
                "kind": p.kind,
                "value": float(p.value or 0),
                "plan_keys": p.plan_keys,
                "max_uses": int(p.max_uses or 0),
                "used_count": int(p.used_count or 0),
                "per_user_limit": int(p.per_user_limit or 0),
                "is_active": bool(p.is_active),
                "expires_at": p.expires_at,
                "created_at": p.created_at,
                "paid": agg["paid"],
                "pending": agg["pending"],
                "failed": agg["failed"],
                "unique_users": agg["unique_users"],
                "last_used_at": agg["last_used_at"],
                "revenue": revenue_by_code.get(p.code, 0.0),
            }
        )
    promo_items.sort(key=lambda x: (-x["paid"], -(x["pending"]), x["code"]))

    return {
        "total_codes": len(promos),
        "active_codes": sum(1 for p in promos if p.is_active),
        "paid_uses": total["paid"],
        "pending_uses": total["pending"],
        "failed_uses": total["failed"],
        "unique_users": int(unique_users or 0),
        "revenue": sum(revenue_by_code.values()),
        "promos": promo_items,
    }


async def upsert_user(
    tg_id: int, username: str | None, bot_id: int | None = None
) -> bool:
    """Создать/обновить пользователя. True — пользователь появился впервые."""
    async with SessionMaker() as session:
        user = await session.get(User, tg_id)
        created = user is None
        if created:
            session.add(User(id=tg_id, username=username, bot_id=bot_id))
        else:
            user.username = username
            if bot_id:
                user.bot_id = bot_id
        await session.commit()
        if bot_id:
            _bot_id_cache[tg_id] = bot_id
        return created


# Кэш последнего бота пользователя: не пишем в БД на каждый апдейт.
_bot_id_cache: dict[int, int] = {}


async def remember_user_bot(tg_id: int, bot_id: int) -> None:
    """Запомнить бота, в котором пользователь совершил действие."""
    if not tg_id or not bot_id:
        return
    if _bot_id_cache.get(tg_id) == bot_id:
        return
    async with SessionMaker() as session:
        user = await session.get(User, tg_id)
        if user and user.bot_id != bot_id:
            user.bot_id = bot_id
            await session.commit()
    _bot_id_cache[tg_id] = bot_id


async def is_user_banned(tg_id: int) -> bool:
    async with SessionMaker() as session:
        u = await session.get(User, tg_id)
        return bool(u and u.is_banned)


# ========= РЕФЕРАЛЫ =========
REF_CODE_ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789"


def _gen_ref_code() -> str:
    import random
    return "ref_" + "".join(random.choice(REF_CODE_ALPHABET) for _ in range(8))


async def ensure_referral_code(tg_id: int, username: str | None) -> str:
    """Гарантирует реферальный код пользователя (локально, лениво)."""
    async with SessionMaker() as session:
        u = await session.get(User, tg_id)
        if not u:
            u = User(id=tg_id, username=username)
            session.add(u)
        if not u.referral_code:
            u.referral_code = _gen_ref_code()
        await session.commit()
        return u.referral_code


async def get_user(tg_id: int) -> User | None:
    async with SessionMaker() as session:
        return await session.get(User, tg_id)


async def get_active_subscription(tg_id: int) -> Subscription | None:
    """Получить активную подписку пользователя.

    У пользователя теоретически может быть несколько активных записей
    (например, после повторных покупок), поэтому берём самую позднюю.
    """
    from sqlalchemy import select
    from datetime import datetime
    async with SessionMaker() as session:
        return (await session.scalars(
            select(Subscription)
            .where(Subscription.user_id == tg_id)
            .where(Subscription.status == "active")
            .where(Subscription.expires_at > datetime.utcnow())
            .order_by(Subscription.expires_at.desc())
            .limit(1)
        )).first()


async def find_user_by_ref_code(code: str) -> User | None:
    async with SessionMaker() as session:
        return (await session.scalars(select(User).where(User.referral_code == code))).first()


async def attach_referral(invited_tg_id: int, username: str | None, inviter_tg_id: int) -> bool:
    """Локальная привязка «кто кого пригласил». True — привязали впервые."""
    if invited_tg_id == inviter_tg_id:
        return False
    async with SessionMaker() as session:
        u = await session.get(User, invited_tg_id)
        if not u:
            u = User(id=invited_tg_id, username=username)
            session.add(u)
        if u.invited_by:
            return False  # уже приглашён кем-то — не перезаписываем
        u.invited_by = inviter_tg_id
        await session.commit()
        return True


async def mirror_reward(inviter_tg_id: int, amount: float):
    """Локальное зеркало начисления 40% (источник истины — сайт)."""
    async with SessionMaker() as session:
        u = await session.get(User, inviter_tg_id)
        if u:
            u.referral_balance = (u.referral_balance or 0) + amount
            await session.commit()


async def mirror_spend(tg_id: int, amount: float) -> bool:
    """Локальное списание баланса на покупку. False — не хватает."""
    async with SessionMaker() as session:
        u = await session.get(User, tg_id)
        if not u or (u.referral_balance or 0) < amount:
            return False
        u.referral_balance = (u.referral_balance or 0) - amount
        u.referral_spent = (u.referral_spent or 0) + amount
        await session.commit()
        return True


async def report_referral_reward(payer_tg_id: int, amount_rub: float, payment_note: str = "") -> float:
    """
    Вызывается из места, где фиксируется реальный платёж приглашённого.
    Начисляет пригласившему 40% локально (мгновенно видит в чате) и
    кладёт событие на сайт через outbox. Возвращает сумму начисления.
    """
    payer = await get_user(payer_tg_id)
    if not payer or not payer.invited_by:
        return 0.0

    inviter_id = payer.invited_by
    reward = round(amount_rub * 0.4, 2)
    await mirror_reward(inviter_id, reward)

    from web_client import web_post
    await web_post(
        "referral_reward",
        "/api/referrals/event",
        {
            "tgId": str(payer_tg_id),
            "fromTgId": str(inviter_id),
            "amount": int(round(amount_rub * 100)),  # сайт считает 40% сам
            "note": payment_note,
        },
    )
    return reward


# ========= СВОДКА ДЛЯ ШАПКИ АДМИНКИ =========
async def get_admin_summary() -> dict:
    now = _utcnow()
    start_of_day = now.replace(hour=0, minute=0, second=0, microsecond=0)

    async with SessionMaker() as session:
        total = await session.scalar(select(func.count()).select_from(User)) or 0
        new_today = await session.scalar(
            select(func.count()).select_from(User).where(User.created_at >= start_of_day)
        ) or 0
        subs_active = await session.scalar(
            select(func.count()).select_from(Subscription).where(Subscription.expires_at > now)
        ) or 0
        turnover = await session.scalar(
            select(func.coalesce(func.sum(Payment.amount), 0))
        ) or 0
        sales_today = await session.scalar(
            select(func.coalesce(func.sum(Payment.amount), 0)).where(
                Payment.kind == "subscription", Payment.created_at >= start_of_day
            )
        ) or 0

    return {
        "total": total, "new_today": new_today, "subs_active": subs_active,
        "turnover": float(turnover), "sales_today": float(sales_today),
    }


# ========= ПОЛНАЯ СТАТИСТИКА =========
async def get_stats() -> dict:
    now = _utcnow()
    start_of_day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    week_ago = now - timedelta(days=7)
    month_ago = now - timedelta(days=30)

    async with SessionMaker() as session:
        total = await session.scalar(select(func.count()).select_from(User)) or 0
        new_day = await session.scalar(
            select(func.count()).select_from(User).where(User.created_at >= start_of_day)
        ) or 0
        new_week = await session.scalar(
            select(func.count()).select_from(User).where(User.created_at >= week_ago)
        ) or 0
        new_month = await session.scalar(
            select(func.count()).select_from(User).where(User.created_at >= month_ago)
        ) or 0

        plans = (await session.scalars(select(Plan).order_by(Plan.sort))).all()
        subs = (await session.scalars(
            select(Subscription).where(Subscription.expires_at > now)
        )).all()

        # Ручные выдачи из админки (provider='admin', сумма 0) не считаем покупками.
        buys_count = await session.scalar(
            select(func.count()).select_from(Payment).where(
                Payment.kind == "subscription", Payment.provider != "admin"
            )
        ) or 0
        buys_sum = await session.scalar(
            select(func.coalesce(func.sum(Payment.amount), 0)).where(
                Payment.kind == "subscription", Payment.provider != "admin"
            )
        ) or 0
        topups_count = await session.scalar(
            select(func.count()).select_from(Payment).where(Payment.kind == "topup")
        ) or 0
        topups_sum = await session.scalar(
            select(func.coalesce(func.sum(Payment.amount), 0)).where(Payment.kind == "topup")
        ) or 0

    return {
        "total": total, "new_day": new_day, "new_week": new_week, "new_month": new_month,
        "plans": plans,
        "subs_total": len(subs),
        "subs_paid": sum(1 for s in subs if s.expires_at - now >= timedelta(days=3)),
        "plan_counts": Counter(s.plan for s in subs),
        "buys_count": buys_count, "buys_sum": float(buys_sum),
        "topups_count": topups_count, "topups_sum": float(topups_sum),
    }


def fmt_money(v: float) -> str:
    return f"{v:,.0f}".replace(",", " ")

async def create_payment(
    tg_id: int,
    plan_key: str,
    amount: float,
    payment_method: str = "sbp",
    user_email: str | None = None,
    provider: str = "platega",
) -> dict:
    """
    Создаёт платёж через выбранный провайдер (platega | rollypay) и пишет
    запись в БД бота. Тонкая обёртка над payments.service.

    Возвращает: {'payment_url': str, 'payment_id': str, 'order_id': str, 'provider': str}.
    Если провайдер не активен — выбрасывает PaymentUnavailable.
    """
    import json
    from uuid import uuid4

    from payments import (
        CreatePaymentInput,
        PaymentProviderError,
        active_providers,
        create_payment as service_create_payment,
        get_provider,
    )

    amount = float(amount)
    if amount <= 0:
        raise ValueError("Некорректная сумма платежа")
    limit = MAX_TRANSACTION_RUB
    if amount > limit:
        raise ValueError(
            f"Сумма одной транзакции не может превышать {limit:.0f} ₽"
        )

    user_email = (user_email or "").strip()
    if not user_email:
        raise ValueError("Не указан email для чека")

    provider_id = (provider or "platega").strip().lower()
    try:
        get_provider(provider_id)
    except PaymentProviderError as exc:
        raise PaymentUnavailable(str(exc)) from exc

    current_settings = await get_settings()
    if provider_id not in active_providers(current_settings):
        raise PaymentUnavailable("Платёжный провайдер не подключён")

    order_id = str(uuid4())
    payment = Payment(
        user_id=tg_id,
        amount=amount,
        kind="subscription",
        order_id=order_id,
        provider=provider_id,
        status="pending",
        meta=json.dumps(
            {"plan_key": plan_key, "payment_method": payment_method, "provider": provider_id}
        ),
    )

    async with SessionMaker() as session:
        session.add(payment)
        await session.commit()
        await session.refresh(payment)
        user = await session.get(User, tg_id)
        username = user.username if user else None

    # В автономном режиме ни сайта, ни мини-приложения нет: после оплаты
    # возвращаем пользователя в Telegram-бота.
    if is_autonomous(current_settings):
        app_url = f"https://t.me/{settings.bot_username}"
        success_path = ""
        failed_path = ""
    else:
        app_url = settings.web_app_url or settings.site_url
        success_path = "/dashboard?payment=success"
        failed_path = "/plans?payment=failed"
    if not app_url.startswith("http"):
        app_url = f"https://{app_url}"

    data = CreatePaymentInput(
        order_id=order_id,
        amount=amount,
        payment_method=payment_method,
        plan_key=plan_key,
        user_id=tg_id,
        user_email=user_email,
        username=f"@{username}" if username else None,
        return_url=f"{app_url.rstrip('/')}{success_path}",
        failed_url=f"{app_url.rstrip('/')}{failed_path}",
    )

    try:
        result = await service_create_payment(provider_id, data)
    except PaymentProviderError as exc:
        async with SessionMaker() as session:
            await session.execute(
                update(Payment).where(Payment.order_id == order_id).values(status="failed")
            )
            await session.commit()
        if exc.status:
            raise Exception(str(exc)) from exc
        raise PaymentUnavailable(str(exc)) from exc

    id_field = "rollypay_id" if provider_id == "rollypay" else "platega_id"
    async with SessionMaker() as session:
        await session.execute(
            update(Payment)
            .where(Payment.order_id == order_id)
            .values(
                **{id_field: result.payment_id or None},
                status="created",
                payment_url=result.payment_url,
            )
        )
        await session.commit()

    await _notify_web_payment_created(
        order_id,
        result.payment_id,
        amount,
        plan_key,
        tg_id,
        provider=provider_id,
    )
    return {
        "payment_url": result.payment_url,
        "payment_id": result.payment_id,
        "order_id": order_id,
        "provider": provider_id,
    }


async def _notify_web_payment_created(
    order_id: str,
    payment_id: str | None,
    amount: float,
    plan_key: str,
    tg_id: int,
    provider: str = "platega",
) -> None:
    """Уведомляем сайт о созданном платеже (best-effort)."""
    s = await get_settings()
    if is_autonomous(s):
        return
    if not (
        settings.web_api_url
        and settings.web_api_url.startswith("http")
        and settings.WEBHOOK_SECRET
    ):
        return

    import hashlib
    import hmac
    import json

    import aiohttp

    try:
        webhook_payload = {
            "eventId": f"bot_payment_{order_id}",
            "kind": "platega_payment_created",
            "payload": {
                "orderId": order_id,
                "paymentId": payment_id,
                "amount": amount,
                "planKey": plan_key,
                "userId": tg_id,
                "provider": provider,
            },
        }
        webhook_url = (settings.WEB_PAYMENT_WEBHOOK_URL or "").strip()
        if not webhook_url:
            webhook_url = f"{settings.web_api_url.rstrip('/')}/api/webhooks/platega"
        raw_body = json.dumps(webhook_payload, sort_keys=True, separators=(",", ":"))
        signature = hmac.new(
            settings.WEBHOOK_SECRET.encode(),
            raw_body.encode(),
            hashlib.sha256,
        ).hexdigest()
        async with aiohttp.ClientSession() as session:
            async with session.post(
                webhook_url,
                data=raw_body.encode(),
                headers={
                    "Content-Type": "application/json",
                    "x-webhook-signature": signature,
                },
            ):
                pass
    except Exception as exc:  # noqa: BLE001
        log.warning("web payment notify failed: %s", exc)


# ========= УВЕДОМЛЕНИЯ: БАЗОВЫЕ ХЕЛПЕРЫ =========

async def get_notifications_since() -> datetime | None:
    async with SessionMaker() as session:
        s = await session.get(Settings, 1)
        return s.notifications_since if s else None


async def is_notified(key: str) -> bool:
    async with SessionMaker() as session:
        return await session.get(NotificationLog, key) is not None


async def mark_notified(key: str, kind: str = "", user_id: int | None = None) -> bool:
    """Атомарно фиксирует отправку. False — ключ уже был."""
    async with SessionMaker() as session:
        if await session.get(NotificationLog, key):
            return False
        session.add(NotificationLog(key=key[:160], kind=kind[:32], user_id=user_id))
        try:
            await session.commit()
        except Exception:
            await session.rollback()
            return False
    return True


async def latest_user_subscription(tg_id: int) -> Subscription | None:
    async with SessionMaker() as session:
        return (
            await session.scalars(
                select(Subscription)
                .where(Subscription.user_id == tg_id)
                .order_by(Subscription.expires_at.desc())
                .limit(1)
            )
        ).first()


async def latest_paid_meta(tg_id: int) -> dict:
    """Мета последнего оплаченного платежа (plan_id, devices, traffic_gb и т.д.)."""
    async with SessionMaker() as session:
        row = (
            await session.scalars(
                select(Payment)
                .where(Payment.user_id == tg_id, Payment.status == "paid")
                .order_by(Payment.created_at.desc())
                .limit(1)
            )
        ).first()
    if not row or not row.meta:
        return {}
    try:
        return json.loads(row.meta)
    except Exception:
        return {}


async def user_wallet_balance(tg_id: int) -> float:
    async with SessionMaker() as session:
        u = await session.get(User, tg_id)
        return float(u.wallet_balance or 0) if u else 0.0


async def users_with_soon_expiring(now: datetime, horizon: datetime, limit: int = 200) -> list[User]:
    async with SessionMaker() as session:
        uid_rows = (
            await session.scalars(
                select(Subscription.user_id)
                .where(
                    Subscription.status == "active",
                    Subscription.expires_at > now - timedelta(days=1),
                    Subscription.expires_at <= horizon,
                )
                .distinct()
                .limit(limit)
            )
        ).all()
        if not uid_rows:
            return []
        return list(
            (await session.scalars(select(User).where(User.id.in_(uid_rows)))).all()
        )


async def active_subscription_users(limit: int = 100) -> list[User]:
    """Пользователи с активной подпиской — для проверки устройств."""
    async with SessionMaker() as session:
        uid_rows = (
            await session.scalars(
                select(Subscription.user_id)
                .where(
                    Subscription.status == "active",
                    Subscription.expires_at > _utcnow(),
                )
                .distinct()
                .limit(limit)
            )
        ).all()
        if not uid_rows:
            return []
        return list(
            (await session.scalars(select(User).where(User.id.in_(uid_rows)))).all()
        )


async def get_device_snapshot(tg_id: int) -> DeviceSnapshot | None:
    async with SessionMaker() as session:
        return await session.get(DeviceSnapshot, tg_id)


async def save_device_snapshot(tg_id: int, devices: list[dict], limit: int | None) -> None:
    async with SessionMaker() as session:
        snap = await session.get(DeviceSnapshot, tg_id)
        payload = json.dumps(devices, ensure_ascii=False)
        if snap:
            snap.devices_json = payload
            snap.device_limit = limit
            snap.checked_at = _utcnow()
        else:
            session.add(
                DeviceSnapshot(
                    user_id=tg_id,
                    devices_json=payload,
                    device_limit=limit,
                    checked_at=_utcnow(),
                )
            )
        await session.commit()
