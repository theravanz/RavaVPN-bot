"""
Фоновые уведомления по общей базе бота.

Сайт, мини-приложение и бот пишут платежи/подписки в одни и те же таблицы,
поэтому воркеру не нужны отдельные вебхуки: он добирает события из БД.
Идемпотентность — через таблицу notification_log.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta

from aiogram import Bot
from sqlalchemy import select, update

from database import (
    DeviceSnapshot,
    Payment,
    SessionMaker,
    Subscription,
    User,
    _utcnow,
    active_subscription_users,
    get_device_snapshot,
    get_notifications_since,
    get_plan,
    get_settings,
    get_user,
    is_notified,
    latest_user_subscription,
    mark_notified,
    save_device_snapshot,
    sync_promo_redemptions,
    users_with_soon_expiring,
)
from notifications import (
    build_crypto_failed_text,
    build_device_text,
    build_expiring_text,
    build_new_user_admin,
    build_payment_admin,
    build_payment_failed_admin,
    build_payment_reminder_text,
    build_purchase_text,
    build_subscription_admin,
    build_topup_text,
    device_kb,
    fmt_money,
    pay_kb,
    plan_context,
    send_admin,
    send_user,
    subscription_kb,
)
from bot_pool import bot_for_user
from web_client import fetch_vpn_overview

log = logging.getLogger(__name__)

PAYMENT_REMINDER_MINUTES = 30
DEVICE_CHECK_MINUTES = 10
DEVICE_BATCH = 15


# ========= ПОДГОТОВКА =========

async def log_new_user(bot: Bot, tg_id: int, username: str | None = None) -> None:
    key = f"user:{tg_id}"
    if await is_notified(key):
        return
    user = await get_user(tg_id)
    if user:
        text = build_new_user_admin(user, username=username)
    else:
        uname = f" · @{username}" if username else ""
        text = (
            "🆕 <b>Новый пользователь</b>\n\n"
            f"👤 <a href=\"tg://user?id={tg_id}\">{tg_id}</a>{uname}"
        )
    target_bot = await bot_for_user(tg_id, bot)
    await send_admin(target_bot, text, kind="new_user")
    await mark_notified(key, "new_user", tg_id)


async def _meta(payment: Payment) -> dict:
    if not payment.meta:
        return {}
    try:
        data = json.loads(payment.meta)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


# ========= ПОЛЬЗОВАТЕЛИ =========

async def notify_new_users(bot: Bot) -> None:
    since = await get_notifications_since()
    if not since:
        return
    async with SessionMaker() as session:
        users = (
            await session.scalars(
                select(User)
                .where(User.created_at >= since)
                .order_by(User.created_at.asc())
                .limit(100)
            )
        ).all()
    for user in users:
        await log_new_user(bot, user.id, user.username)


# ========= ПЛАТЕЖИ =========

async def notify_paid_payments(bot: Bot) -> None:
    since = await get_notifications_since()
    if not since:
        return
    now = _utcnow()
    async with SessionMaker() as session:
        payments = (
            await session.scalars(
                select(Payment)
                .where(Payment.status == "paid", Payment.created_at >= since)
                .order_by(Payment.created_at.asc())
                .limit(200)
            )
        ).all()

    for payment in payments:
        key = f"payment_paid:{payment.id}"
        if await is_notified(key):
            continue

        user = await get_user(payment.user_id)
        if not user or user.is_banned:
            await mark_notified(key, "payment_paid", payment.user_id)
            continue

        meta = await _meta(payment)
        method = meta.get("payment_method") or meta.get("method")
        s = await get_settings()
        target_bot = await bot_for_user(user.id, bot)

        if payment.kind == "subscription":
            if meta.get("gift") or meta.get("is_gift"):
                bot_username = (settings.bot_username or "").lstrip("@")
                gift_url = (
                    f"https://t.me/{bot_username}?start=gift_{payment.order_id}"
                    if bot_username and payment.order_id else ""
                )
                text = (
                    "🎁 <b>Подарок оплачен!</b>\n\n"
                    "Отправьте эту ссылку другу, чтобы он активировал подписку:\n"
                    f"{gift_url}"
                )
                await send_user(target_bot, user.id, text, subscription_kb(s))
                label = "Подарочная подписка"
            else:
                sub = await latest_user_subscription(user.id)
            # Вебхук сайта мог ещё не создать подписку — подождём следующий тик.
                if not (meta.get("gift") or meta.get("is_gift")):
                    if not sub or sub.expires_at <= now:
                        if payment.created_at > now - timedelta(minutes=10):
                            continue
                        text = (
                            "✅ <b>Оплата получена</b>\n\n"
                            f"💰 Сумма: <b>{fmt_money(float(payment.amount))} ₽</b>\n\n"
                            "Подписка активируется в течение пары минут."
                        )
                        label = None
                    else:
                        text = await build_purchase_text(user.id, float(payment.amount))
                        label, _, _ = await plan_context(user.id, sub.plan)
                    await send_user(target_bot, user.id, text, subscription_kb(s))
            await send_admin(
                target_bot,
                build_payment_admin(
                    user,
                    amount=float(payment.amount),
                    kind="subscription",
                    plan_label=label,
                    method=str(method) if method else None,
                ),
                kind="purchase",
            )
        else:
            await send_user(
                target_bot,
                user.id,
                await build_topup_text(user.id, float(payment.amount)),
                subscription_kb(s),
            )
            await send_admin(
                target_bot,
                build_payment_admin(
                    user,
                    amount=float(payment.amount),
                    kind="topup",
                    method=str(method) if method else None,
                ),
                kind="topup",
            )

        await mark_notified(key, "payment_paid", user.id)


async def notify_failed_payments(bot: Bot) -> None:
    since = await get_notifications_since()
    if not since:
        return
    async with SessionMaker() as session:
        payments = (
            await session.scalars(
                select(Payment)
                .where(Payment.status.in_(["failed", "cancelled"]), Payment.created_at >= since)
                .order_by(Payment.created_at.asc())
                .limit(100)
            )
        ).all()

    for payment in payments:
        key = f"payment_failed:{payment.id}"
        if await is_notified(key):
            continue

        meta = await _meta(payment)
        method = str(meta.get("payment_method") or meta.get("method") or "").lower()
        user = await get_user(payment.user_id)
        if not user or user.is_banned:
            await mark_notified(key, "payment_failed", payment.user_id)
            continue

        # Клиенту — только про крипту: остальные отказы он видит в интерфейсе.
        target_bot = await bot_for_user(user.id, bot)
        if method == "crypto":
            s = await get_settings()
            await send_user(
                target_bot,
                user.id,
                build_crypto_failed_text(s),
                pay_kb(s, payment.payment_url),
            )
        await send_admin(
            target_bot,
            build_payment_failed_admin(user, float(payment.amount), method or None),
            kind="payment_failed",
        )
        await mark_notified(key, "payment_failed", user.id)


async def remind_pending_payments(bot: Bot) -> None:
    """Через 30 минут после создания счёта — одно напоминание."""
    now = _utcnow()
    cutoff = now - timedelta(minutes=PAYMENT_REMINDER_MINUTES)
    old_cutoff = now - timedelta(days=7)
    async with SessionMaker() as session:
        payments = (
            await session.scalars(
                select(Payment)
                .where(
                    Payment.status.in_(["pending", "created"]),
                    Payment.created_at <= cutoff,
                    Payment.created_at >= old_cutoff,
                )
                .order_by(Payment.created_at.asc())
                .limit(100)
            )
        ).all()

    for payment in payments:
        key = f"payment_remind:{payment.id}"
        if await is_notified(key):
            continue

        # Пока воркер думал, пользователь мог оплатить.
        async with SessionMaker() as session:
            fresh = await session.get(Payment, payment.id)
        if not fresh or fresh.status not in {"pending", "created"}:
            continue

        user = await get_user(fresh.user_id)
        if not user or user.is_banned:
            await mark_notified(key, "payment_remind", fresh.user_id)
            continue

        meta = await _meta(fresh)
        plan_key = meta.get("plan_key")
        label = None
        if plan_key:
            plan = await get_plan(str(plan_key))
            label = plan.name if plan else str(plan_key)

        s = await get_settings()
        await send_user(
            await bot_for_user(user.id, bot),
            user.id,
            build_payment_reminder_text(float(fresh.amount), label),
            pay_kb(s, fresh.payment_url),
        )
        await mark_notified(key, "payment_remind", user.id)


# ========= ПОДПИСКИ =========

async def notify_new_subscriptions(bot: Bot) -> None:
    since = await get_notifications_since()
    if not since:
        return
    async with SessionMaker() as session:
        subs = (
            await session.scalars(
                select(Subscription)
                .where(Subscription.created_at >= since)
                .order_by(Subscription.created_at.asc())
                .limit(200)
            )
        ).all()

    for sub in subs:
        key = f"subscription:{sub.id}"
        if await is_notified(key):
            continue
        user = await get_user(sub.user_id)
        if not user or user.is_banned:
            await mark_notified(key, "subscription", sub.user_id)
            continue
        label, _, _ = await plan_context(user.id, sub.plan)
        await send_admin(
            await bot_for_user(user.id, bot),
            build_subscription_admin(user, sub, label),
            kind="subscription",
        )
        await mark_notified(key, "subscription", user.id)


async def notify_expiring(bot: Bot) -> None:
    now = _utcnow()
    users = await users_with_soon_expiring(now, now + timedelta(days=1), limit=200)
    s = await get_settings()

    for user in users:
        if user.is_banned:
            continue
        sub = await latest_user_subscription(user.id)
        if not sub or sub.status != "active":
            continue

        if sub.expires_at <= now:
            stage = "expired"
            key = f"sub_expired:{sub.id}"
        elif sub.expires_at <= now + timedelta(hours=1):
            stage = "1h"
            key = f"sub_1h:{sub.id}"
        elif sub.expires_at <= now + timedelta(days=1):
            stage = "24h"
            key = f"sub_24h:{sub.id}"
        else:
            continue

        if await is_notified(key):
            continue

        text = await build_expiring_text(user.id, sub, stage)
        await send_user(
            await bot_for_user(user.id, bot),
            user.id,
            text,
            subscription_kb(s, manage_label="💰 Продлить подписку"),
        )
        if stage == "expired":
            async with SessionMaker() as session:
                await session.execute(
                    update(Subscription)
                    .where(Subscription.id == sub.id, Subscription.expires_at <= now)
                    .values(status="expired")
                )
                await session.commit()
        await mark_notified(key, "subscription_expiry", user.id)


# ========= УСТРОЙСТВА REMNAWAVE =========

async def _sub_for_devices(user_id: int) -> Subscription | None:
    sub = await latest_user_subscription(user_id)
    if not sub or sub.expires_at <= _utcnow():
        return None
    return sub


async def check_new_devices(bot: Bot) -> None:
    now = _utcnow()
    users = await active_subscription_users(limit=120)
    if not users:
        return

    # Ротация: не дёргаем панель по всем пользователям сразу.
    candidates: list[User] = []
    for user in users:
        snap = await get_device_snapshot(user.id)
        if snap is None or not snap.checked_at or snap.checked_at <= now - timedelta(minutes=DEVICE_CHECK_MINUTES):
            candidates.append(user)
            if len(candidates) >= DEVICE_BATCH:
                break

    for user in candidates:
        if user.is_banned:
            continue
        sub = await _sub_for_devices(user.id)
        if not sub:
            continue

        overview = await fetch_vpn_overview(user.id)
        if not overview or not overview.get("configured") or not overview.get("linked"):
            # Панель/сайт недоступны — не считаем это новой проверкой.
            continue

        devices_block = overview.get("devices") or {}
        current = devices_block.get("items") or []
        limit = devices_block.get("limit") or sub.devices
        limit = int(limit) if limit else None

        snap = await get_device_snapshot(user.id)
        previous: list[dict] = []
        if snap and snap.devices_json:
            try:
                parsed = json.loads(snap.devices_json)
                if isinstance(parsed, list):
                    previous = [d for d in parsed if isinstance(d, dict)]
            except Exception:
                previous = []

        prev_hwids = {str(d.get("hwid")) for d in previous if d.get("hwid")}
        new_devices = [
            d for d in current
            if d.get("hwid") and str(d.get("hwid")) not in prev_hwids
        ]

        # Первая проверка — это baseline, без уведомлений.
        if snap is not None:
            free = max(0, (limit or len(current)) - len(current))
            s = await get_settings()
            for device in new_devices:
                text = await build_device_text(
                    user.id, device, free=free, limit=limit
                )
                await send_user(
                    await bot_for_user(user.id, bot), user.id, text, device_kb(s)
                )

        await save_device_snapshot(user.id, current, limit)


# ========= ЦИКЛ =========

async def notification_worker(bot: Bot) -> None:
    tick = 0
    while True:
        try:
            await notify_new_users(bot)
            await sync_promo_redemptions()
            await remind_pending_payments(bot)
            await notify_failed_payments(bot)
            await notify_paid_payments(bot)
            await notify_new_subscriptions(bot)

            # Тяжёлые проверки — раз в 5 минут.
            if tick % 5 == 0:
                await notify_expiring(bot)
                await check_new_devices(bot)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.exception("notification worker error: %s", exc)
        tick += 1
        await asyncio.sleep(60)
