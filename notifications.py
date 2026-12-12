"""
Уведомления клиентам и владельцу бота.

Правило отображения сайта:
- settings.site_enabled = True  → можно показывать ссылки на веб-сайт;
- settings.site_enabled = False → ни одного упоминания сайта у клиента.
  Мини-приложение при этом продолжает работать: это отдельный интерфейс,
  который ходит в тот же web API, но не требует ссылок на сайт.
"""

from __future__ import annotations

import html
import json
import logging
from datetime import datetime, timedelta, timezone

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import InlineKeyboardMarkup, WebAppInfo
from aiogram.utils.keyboard import InlineKeyboardBuilder

from config import get_admin_ids, settings
from database import (
    MiniappTariff,
    Plan,
    Settings,
    Subscription,
    User,
    get_miniapp_tariffs,
    get_plan,
    get_settings,
    get_user,
    is_autonomous,
    latest_user_subscription,
    latest_paid_meta,
    user_wallet_balance,
)

log = logging.getLogger(__name__)

DEFAULT_SUPPORT_URL = "https://t.me/ravaconnecthelp"


# ========= ОБЩИЕ ХЕЛПЕРЫ =========

def site_visible(s: Settings | None) -> bool:
    """Показывать ли клиенту сайт.

    Автономный режим полностью отключает сайт, а site_enabled лишь скрывает
    ссылки (мини-приложение при этом продолжает работать).
    """
    if not s:
        return True
    if is_autonomous(s):
        return False
    return bool(getattr(s, "site_enabled", True))


def site_url(s: Settings | None) -> str | None:
    """Публичный адрес сайта, если он включён и настроен."""
    if not site_visible(s):
        return None
    url = (getattr(s, "site_url", "") or settings.web_app_url or "").strip()
    if not url:
        return None
    if not url.startswith("http"):
        url = f"https://{url}"
    return url.rstrip("/")


def miniapp_visible(s: Settings | None) -> bool:
    """Мини-приложение не зависит от видимости веб-сайта.

    В автономном режиме мини-приложение отключается вместе с сайтом:
    остаётся только сам бот.
    """
    if s is not None and is_autonomous(s):
        return False
    return bool((settings.miniapp_url or "").strip())


def miniapp_url(s: Settings | None) -> str | None:
    if not miniapp_visible(s):
        return None
    url = (settings.miniapp_url or "").strip()
    if not url:
        return None
    if not url.startswith("http"):
        url = f"https://{url}"
    return url.rstrip("/")


def support_url(s: Settings | None) -> str:
    return (getattr(s, "support_url", "") or DEFAULT_SUPPORT_URL).strip()


def fmt_money(value: float | int) -> str:
    return f"{float(value):,.0f}".replace(",", " ")


def _parse_offset(raw: str | None) -> timezone:
    try:
        text = (raw or "UTC+03:00").strip()
        sign = -1 if "-" in text else 1
        digits = text.replace("UTC", "").replace("+", "").replace("-", "")
        hours, minutes = (digits.split(":") + ["0"])[:2]
        return timezone(sign * timedelta(hours=int(hours), minutes=int(minutes)))
    except Exception:
        return timezone(timedelta(hours=3))


def _as_local(dt: datetime, s: Settings | None) -> datetime:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(_parse_offset(getattr(s, "timezone_offset", "UTC+03:00")))


def format_msk(dt: datetime, s: Settings | None) -> str:
    """«09.12 в 11:16 МСК» — для сообщений клиенту."""
    local = _as_local(dt, s)
    return f"{local:%d.%m в %H:%M} МСК"


def format_when(dt: datetime, s: Settings | None, now: datetime | None = None) -> str:
    local = _as_local(dt, s)
    now_local = _as_local(now or datetime.utcnow(), s)
    same_day = local.date() == now_local.date()
    tomorrow = local.date() == (now_local + timedelta(days=1)).date()
    if same_day:
        return f"сегодня в {local:%H:%M} МСК"
    if tomorrow:
        return f"завтра в {local:%H:%M} МСК"
    return f"{local:%d.%m в %H:%M} МСК"


def _esc(value: str | None) -> str:
    return html.escape(value or "")


# ========= ОТПРАВКА =========

def _normalize_channel(raw: str) -> str | int | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    if raw.lstrip("-").isdigit():
        return int(raw)
    if raw.startswith("https://t.me/"):
        raw = raw[len("https://t.me/"):].strip("/")
        if raw.startswith("+") or raw.startswith("joinchat/"):
            return None
    return raw if raw.startswith("@") else f"@{raw}"


async def send_admin(
    bot: Bot,
    text: str,
    kb: InlineKeyboardMarkup | None = None,
    *,
    kind: str = "log",
) -> bool:
    """Лог в закрытый канал, если задан; иначе — в ЛС владельцам бота."""
    s = await get_settings()
    channel = _normalize_channel(getattr(s, "logs_channel", "") or "")
    if channel:
        try:
            await bot.send_message(
                chat_id=channel,
                text=text,
                reply_markup=kb,
                disable_web_page_preview=True,
            )
            return True
        except TelegramAPIError as exc:
            log.warning("logs channel unavailable (%s): %s", kind, exc)
        except Exception as exc:  # noqa: BLE001
            log.warning("logs channel unavailable (%s): %s", kind, exc)

    sent = False
    for admin_id in get_admin_ids():
        try:
            await bot.send_message(
                admin_id,
                text,
                reply_markup=kb,
                disable_web_page_preview=True,
            )
            sent = True
        except Exception as exc:  # noqa: BLE001
            log.warning("admin DM unavailable for %s: %s", admin_id, exc)
    if not sent:
        log.warning("no notification destination configured (logs_channel/admin_ids)")
    return sent


async def send_user(
    bot: Bot,
    tg_id: int,
    text: str,
    kb: InlineKeyboardMarkup | None = None,
) -> bool:
    try:
        await bot.send_message(
            tg_id,
            text,
            reply_markup=kb,
            disable_web_page_preview=True,
        )
        return True
    except Exception as exc:  # noqa: BLE001
        log.info("user %s unreachable: %s", tg_id, exc)
        return False


# ========= КНОПКИ =========

def subscription_kb(s: Settings | None, *, manage_label: str = "💎 Моя подписка") -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    app = miniapp_url(s)
    if app:
        kb.button(text="🚀 Открыть приложение", web_app=WebAppInfo(url=app))
        kb.button(text="🛠 Управление устройствами", web_app=WebAppInfo(url=f"{app}/devices"))
    kb.button(text=manage_label, callback_data="menu:subscribe")
    if not app:
        # Честно: в боте управление устройствами пока в разработке.
        kb.button(text="📱 Мои устройства", callback_data="menu:devices")
    kb.button(text="⬅️ Главное меню", callback_data="menu:main")
    kb.adjust(1)
    return kb.as_markup()


def pay_kb(s: Settings | None, payment_url: str | None) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    app = miniapp_url(s)
    site = site_url(s)
    target = (payment_url or "").strip()

    # 1. Кнопка «Завершить оплату» (приоритет: прямая ссылка на оплату -> Mini App -> Сайт -> Бот)
    if target:
        kb.button(text="💳 Завершить оплату", url=target)
    elif app:
        kb.button(text="💳 Завершить оплату", web_app=WebAppInfo(url=app))
    elif site:
        kb.button(text="💳 Завершить оплату", url=site)
    else:
        kb.button(text="💳 Завершить оплату", callback_data="menu:subscribe")

    # 2. Кнопка «Не получается?»
    kb.button(text="❓ Не получается?", url=support_url(s))
    kb.adjust(1)
    return kb.as_markup()



def device_kb(s: Settings | None) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    app = miniapp_url(s)
    if app:
        kb.button(text="📱 Мои устройства", web_app=WebAppInfo(url=f"{app}/devices"))
    else:
        kb.button(text="📱 Мои устройства", callback_data="menu:devices")
    kb.adjust(1)
    return kb.as_markup()


# ========= ТЕКСТЫ КЛИЕНТУ =========

async def plan_context(tg_id: int, plan_key: str) -> tuple[str, float, str | None]:
    """(название тарифа, месячная цена, plan_id мини-аппа)."""
    meta = await latest_paid_meta(tg_id)
    plan_id = str(meta.get("plan_id") or "").upper() or None
    plan = await get_plan(plan_key)
    name = plan.name if plan else plan_key

    if plan_id:
        tariffs = {t.key: t for t in await get_miniapp_tariffs()}
        tariff = tariffs.get(plan_id)
        if tariff:
            name = tariff.name
            return name, float(tariff.monthly_price), plan_id

    if plan:
        monthly = float(plan.price)
        if plan.days > 31:
            monthly = round(monthly * 30 / plan.days)
        return name, monthly, plan_id
    return name, 0.0, plan_id


async def build_purchase_text(tg_id: int, amount: float) -> str:
    s = await get_settings()
    sub = await latest_user_subscription(tg_id)
    if not sub:
        return f"✅ <b>Оплата получена</b>\n\n💰 Сумма: <b>{fmt_money(amount)} ₽</b>"

    label, _, _ = await plan_context(tg_id, sub.plan)
    days_left = max(0, (sub.expires_at - datetime.utcnow()).days)
    lines = [
        "✅ <b>Оплата получена</b>",
        "",
        f"💎 Подписка <b>{_esc(label)}</b> активна",
        f"📅 Действует до: <b>{_as_local(sub.expires_at, s):%d.%m.%Y}</b>",
        f"📱 Лимит устройств: <b>{sub.devices}</b>",
        f"🕓 Осталось: <b>{days_left} дн.</b>",
    ]
    app = miniapp_url(s)
    if app:
        lines += ["", "Управляйте подпиской и устройствами в приложении."]
    else:
        lines += [
            "",
            "Управление подпиской — в меню бота.",
            "Управление устройствами в боте пока <b>в разработке</b>: "
            "соответствующие кнопки честно сообщат об этом.",
        ]
    return "\n".join(lines)


async def build_topup_text(tg_id: int, amount: float) -> str:
    balance = await user_wallet_balance(tg_id)
    s = await get_settings()
    lines = [
        "✅ <b>Баланс пополнен</b>",
        "",
        f"💰 Зачислено: <b>{fmt_money(amount)} ₽</b>",
        f"💳 Текущий баланс: <b>{fmt_money(balance)} ₽</b>",
    ]
    if miniapp_url(s):
        lines += ["", "Подписку можно продлить в приложении."]
    else:
        lines += ["", "Подписку можно продлить в меню бота."]
    return "\n".join(lines)


def build_payment_reminder_text(amount: float, plan_key: str | None = None) -> str:
    plan_line = f"\nТариф: <b>{_esc(plan_key)}</b>" if plan_key else ""
    return (
        "🔥 <b>Похоже, оплата не дошла</b>\n\n"
        f"Платёж на <b>{fmt_money(amount)} ₽</b> ещё ждёт вас, "
        "завершите его одним кликом."
        f"{plan_line}"
    )


def build_crypto_failed_text(s: Settings | None) -> str:
    return (
        "🔥 <b>Похоже, оплата криптой не завершилась</b>\n\n"
        "Счёт действует час. Попробуйте ещё раз картой, через СБП, криптой "
        "или звёздами Telegram (+10 % к пополнению).\n\n"
        f"Если с оплатой что-то не так, напишите в "
        f"<a href=\"{support_url(s)}\">поддержку</a>."
    )


async def build_expiring_text(tg_id: int, sub: Subscription, stage: str) -> str:
    s = await get_settings()
    label, price, _ = await plan_context(tg_id, sub.plan)
    when = format_when(sub.expires_at, s)
    time_only = _as_local(sub.expires_at, s).strftime("%H:%M")
    tariffs = {t.key: t for t in await get_miniapp_tariffs()}
    lite = tariffs.get("LITE")
    basic = tariffs.get("BASIC")
    ultra = tariffs.get("ULTRA")

    lite_price = fmt_money(float(lite.monthly_price)) if lite else "10"
    lite_gb = lite.base_gb if lite and lite.base_gb is not None else 55
    base_price = fmt_money(float(basic.monthly_price)) if basic else None
    ultra_price = fmt_money(float(ultra.monthly_price)) if ultra else None

    if stage == "24h":
        lines = [
            f"🔥 <b>{_esc(label)} закончится {when}</b>",
            "",
            f"Чтобы <b>{_esc(label)}</b> продлился сам, пополните баланс до "
            f"<b>{fmt_money(price)} ₽</b>."
        ]
        if base_price or ultra_price:
            parts = []
            if base_price:
                parts.append(f"BASIC за {base_price} ₽")
            if ultra_price:
                parts.append(f"ULTRA за {ultra_price} ₽")
            lines.append(" и ".join(parts) + " можно купить сразу.")
        lines += [
            "",
            f"С <b>{lite_price} ₽</b> на балансе включится LITE, "
            f"{lite_gb} ГБ в месяц на одно устройство. "
            "Без денег на балансе VPN отключится.",
        ]
        return "\n".join(lines)

    if stage == "1h":
        return (
            f"🔥 <b>Остался час {_esc(label)}</b>\n\n"
            f"После <b>{time_only} МСК</b> {_esc(label)} продлится, если на балансе "
            f"<b>{fmt_money(price)} ₽</b>. С <b>{lite_price} ₽</b> включится LITE, "
            "без денег VPN отключится."
        )

    # expired
    if miniapp_url(s):
        tail = (
            "Чтобы продолжить, пополните баланс и выберите тариф в приложении.\n"
            "VPN оставили только для оплаты: включите его и откройте мини-приложение"
        )
    else:
        tail = (
            "Чтобы продолжить, пополните баланс и выберите тариф в меню бота.\n"
            "VPN оставили только для оплаты: включите его и откройте меню бота"
        )
    return f"⛔ <b>Подписка закончилась, VPN отключён.</b>\n{tail}"


async def build_device_text(
    tg_id: int,
    device: dict,
    *,
    free: int,
    limit: int | None,
) -> str:
    s = await get_settings()
    name = (
        device.get("deviceModel")
        or device.get("platform")
        or "Новое устройство"
    )
    platform = " ".join(
        str(x) for x in [device.get("platform"), device.get("osVersion")] if x
    ).strip()
    limit_text = str(limit) if limit else "—"
    lines = [
        "🔌 <b>Новое устройство в подписке</b>",
        "",
        f"📱 <b>{_esc(str(name))}</b>",
    ]
    if platform:
        lines.append(f"🌐 {_esc(platform)}")
    lines += [
        f"👥 Свободно слотов: <b>{free} из {limit_text}</b>",
        "",
        "Если это не вы, удалите устройство в меню «Мои устройства».",
    ]
    if not miniapp_url(s):
        lines.append("<i>Раздел управления устройствами в боте пока в разработке.</i>")
    return "\n".join(lines)


# ========= ТЕКСТЫ ВЛАДЕЛЬЦУ =========

def build_new_user_admin(user: User | object, *, username: str | None = None) -> str:
    tg_id = int(getattr(user, "id", 0) or 0)
    uname = username or getattr(user, "username", None)
    created = getattr(user, "created_at", None)
    when = f"\n🕓 {created:%d.%m.%Y %H:%M} UTC" if isinstance(created, datetime) else ""
    return (
        "🆕 <b>Новый пользователь</b>\n\n"
        f"👤 <a href=\"tg://user?id={tg_id}\">{tg_id}</a>"
        + (f" · @{_esc(uname)}" if uname else "")
        + when
    )


def build_payment_admin(
    user: User | None,
    *,
    amount: float,
    kind: str,
    plan_label: str | None = None,
    method: str | None = None,
    status: str = "paid",
) -> str:
    title = "🛒 <b>Новая покупка</b>" if kind == "subscription" else "💰 <b>Пополнение</b>"
    lines = [title, ""]
    if user:
        lines.append(f"👤 <a href=\"tg://user?id={user.id}\">{user.id}</a>"
                     + (f" · @{_esc(user.username)}" if user.username else ""))
    lines.append(f"💵 Сумма: <b>{fmt_money(amount)} ₽</b>")
    if plan_label:
        lines.append(f"💎 Тариф: <b>{_esc(plan_label)}</b>")
    if method:
        lines.append(f"💳 Способ: <b>{_esc(method)}</b>")
    if status != "paid":
        lines.append(f"⚠️ Статус: <b>{_esc(status)}</b>")
    return "\n".join(lines)


def build_subscription_admin(user: User | None, sub: Subscription, label: str) -> str:
    lines = [
        "💎 <b>Новая подписка</b>",
        "",
    ]
    if user:
        lines.append(f"👤 <a href=\"tg://user?id={user.id}\">{user.id}</a>"
                     + (f" · @{_esc(user.username)}" if user.username else ""))
    lines += [
        f"📦 Тариф: <b>{_esc(label)}</b>",
        f"📱 Устройств: <b>{sub.devices}</b>",
        f"📅 До: <b>{sub.expires_at:%d.%m.%Y %H:%M} UTC</b>",
    ]
    return "\n".join(lines)


def build_payment_failed_admin(user: User | None, amount: float, method: str | None) -> str:
    lines = ["⚠️ <b>Платёж не завершён</b>", ""]
    if user:
        lines.append(f"👤 <a href=\"tg://user?id={user.id}\">{user.id}</a>"
                     + (f" · @{_esc(user.username)}" if user.username else ""))
    lines.append(f"💵 Сумма: <b>{fmt_money(amount)} ₽</b>")
    if method:
        lines.append(f"💳 Способ: <b>{_esc(method)}</b>")
    return "\n".join(lines)
