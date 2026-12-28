import asyncio
import json
import uuid
from datetime import datetime, timedelta

import aiohttp
from aiogram import Bot, Router, F
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import func, select

from config import settings
from database import (
    MIN_PRICES, NotificationLog, Payment, Plan, SessionMaker, Settings,
    Subscription, User,
    _utcnow, delete_promo, fmt_money, get_admin_summary, get_miniapp_tariff,
    get_miniapp_tariffs, get_plan, get_plans, get_promo, get_promo_stats,
    get_settings, get_stats,
    is_autonomous, latest_paid_meta,
    list_promos, normalize_promo, platega_configured, promo_plan_label,
    rollypay_configured, save_promo, set_promo_plan_filter, sync_promo_redemptions,
    toggle_promo, update_miniapp_tariff,
)
from filters import IsAdmin
from keyboards import (
    admin_main_kb, back_kb, confirm_kb, custom_menu_kb, emoji_kb, logs_kb,
    main_menu_keyboard, marketing_kb, payments_admin_kb,
    prices_menu_kb, site_mode_kb, trial_kb, tz_kb, user_card_kb,
    users_menu_kb,
)
from pricing import (
    MONTHS,
    custom_monthly,
    custom_range,
    lte_steps,
    months_key,
    months_label,
    price_breakdown,
    traffic_steps,
)

router = Router()
router.message.filter(IsAdmin())
router.callback_query.filter(IsAdmin())


class CustomStates(StatesGroup):
    name = State()
    locations = State()
    photo = State()
    price = State()
    ma_value = State()
    promo_code = State()
    promo_value = State()
    promo_max = State()
    promo_days = State()
    channel = State()
    support = State()
    logs = State()
    emoji_link = State()


class BroadcastStates(StatesGroup):
    waiting = State()
    confirm = State()


class UserStates(StatesGroup):
    search = State()
    grant = State()


CANCEL_HINT = "\n\n<i>Для отмены отправьте -</i>"


# ========= ШАПКА ПАНЕЛИ =========
MODES = [
    ("hybrid", "🔀 Гибрид — бот и сайт работают вместе"),
    ("assistant", "🌐 Помощник сайту — только вход по коду"),
    ("autonomous", "🤖 Автономный — только бот, без сайта"),
]


async def _panel_text() -> str:
    s = await get_settings()
    st = await get_admin_summary()
    mode_label = dict(MODES).get(getattr(s, "bot_mode", "hybrid"), "hybrid")
    return (
        f"🛠 <b>Панель управления франшизой {s.bot_name}</b>\n\n"
        f"🧭 <b>Режим работы:</b> {mode_label}\n\n"
        f"📊 <b>Статистика:</b>\n"
        f"👥 Пользователей: <b>{st['total']}</b> (+{st['new_today']})\n"
        f"💎 Активных подписок: <b>{st['subs_active']}</b>\n"
        f"💰 Оборот бота: <b>{fmt_money(st['turnover'])} ₽</b>\n"
        f"🛒 Продаж сегодня: <b>{fmt_money(st['sales_today'])} ₽</b>\n\n"
        f"💰 <b>ВАШ БАЛАНС:</b> <b>{fmt_money(float(s.balance))} ₽</b>\n\n"
        f"🌐 Веб-панель сайта — кнопка ниже 👇"
    )


async def _render(target: Message, text: str, kb, *, also_delete: Message | None = None):
    try:
        await target.edit_text(text, reply_markup=kb)
    except Exception:
        await target.answer(text, reply_markup=kb)
    if also_delete:
        try:
            await also_delete.delete()
        except Exception:
            pass


@router.message(F.text == "/admin")
async def cmd_admin(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(await _panel_text(), reply_markup=admin_main_kb())


@router.callback_query(F.data == "adm:main")
async def admin_main(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.answer()
    await _render(callback.message, await _panel_text(), admin_main_kb())


@router.callback_query(F.data == "adm:exit")
async def admin_exit(callback: CallbackQuery):
    await callback.answer()
    s = await get_settings()
    try:
        await callback.message.delete()
    except Exception:
        pass
    await callback.message.answer("👾 Главное меню", reply_markup=main_menu_keyboard(s))


@router.callback_query(F.data.in_({"adm:withdraw", "adm:topup", "adm:extra", "adm:utm"}))
async def stub_sections(callback: CallbackQuery):
    await callback.answer("🚧 Раздел в разработке", show_alert=True)


# ========= СТАТИСТИКА =========
@router.callback_query(F.data == "adm:mode")
async def admin_mode_menu(callback: CallbackQuery):
    """Выбор режима работы бота: явно, без переключения по кругу."""
    await callback.answer()
    s = await get_settings()
    current = getattr(s, "bot_mode", "hybrid")

    kb = InlineKeyboardBuilder()
    for key, label in MODES:
        kb.button(
            text=("✅ " if key == current else "") + label,
            callback_data=f"adm:mode:set:{key}",
        )
    kb.button(text="⬅️ Назад", callback_data="adm:main")
    kb.adjust(1)

    await _render(
        callback.message,
        (
            "🧭 <b>Режим работы бота</b>\n\n"
            "• <b>Гибрид</b> — бот и сайт работают вместе.\n"
            "• <b>Помощник сайту</b> — в боте только вход по коду.\n"
            "• <b>Автономный</b> — только бот: сайт и мини-приложение "
            "не используются, все покупки и управление — в самом боте.\n\n"
            "Выберите режим:"
        ),
        kb.as_markup(),
    )


@router.callback_query(F.data.startswith("adm:mode:set:"))
async def admin_mode_set(callback: CallbackQuery):
    """Сохранить выбранный режим работы бота."""
    key = callback.data.rsplit(":", 1)[-1]
    labels = dict(MODES)
    if key not in labels:
        await callback.answer("Неизвестный режим", show_alert=True)
        return

    async with SessionMaker() as session:
        st = await session.get(Settings, 1)
        if st:
            st.bot_mode = key
            await session.commit()

    # В автономном режиме убираем Mini App из меню бота, в гибриде возвращаем.
    await _sync_mini_app_button(await get_settings())

    await callback.answer(f"Режим: {labels[key]}", show_alert=True)
    await _render(callback.message, await _panel_text(), admin_main_kb())


@router.callback_query(F.data.in_({"adm:webpanel", "adm:webpanel_reset"}))
async def admin_webpanel(callback: CallbackQuery):
    """Секретная ссылка веб-панели: показать или сбросить (через сайт)."""
    reset = callback.data.endswith("_reset")
    api = f"{settings.web_api_url}/api/admin/link{'?reset=1' if reset else ''}"
    headers = {"x-bot-secret": settings.telegram_auth_secret, "Content-Type": "application/json"}
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
            async with session.post(api, json={}, headers=headers) as resp:
                data = await resp.json()
                if resp.status == 200 and data.get("url"):
                    text = (
                        "♻️ Ссылка <b>сброшена</b> — старая больше не работает.\n\n"
                        f"🔗 Новая веб-панель:\n<code>{data['url']}</code>\n\n"
                        "Держите адрес в тайне и не пересылайте никому."
                        if reset else
                        "🔗 <b>Веб-панель сайта</b> (статистика, участники, бонусы):\n"
                        f"<code>{data['url']}</code>\n\n"
                        "Держите адрес в тайне. Сбросить можно здесь же или в самой панели."
                    )
                    await _render(callback.message, text, admin_main_kb())
                else:
                    await callback.answer(f"Сайт: {data.get('error', resp.status)}", show_alert=True)
    except Exception as e:
        await callback.answer(f"Сайт недоступен: {e}", show_alert=True)
    await callback.answer()


@router.callback_query(F.data == "adm:stats")
async def admin_stats(callback: CallbackQuery):
    st = await get_stats()
    s = await get_settings()
    await callback.answer()

    plans_lines = "\n".join(
        f"⏰ {p.name}: {st['plan_counts'].get(p.key, 0)}" for p in st["plans"]
    )
    kb = InlineKeyboardBuilder()
    kb.button(text="🎁 Статистика по промокодам", callback_data="adm:promo_stats")
    kb.button(text="⬅️ Назад", callback_data="adm:main")
    kb.adjust(1)
    await _render(
        callback.message,
        f"📊 <b>Статистика бота {s.bot_name}</b>\n\n"
        f"👥 <b>Пользователи</b>\n"
        f"Всего: <b>{st['total']}</b>\n"
        f"Новых за день: <b>{st['new_day']}</b> | "
        f"за неделю: <b>{st['new_week']}</b> | "
        f"за месяц: <b>{st['new_month']}</b>\n\n"
        f"🔑 <b>Активных подписок: {st['subs_total']}</b>\n"
        f"💎 Платных (3+ дня): <b>{st['subs_paid']}</b>\n"
        f"📅 Подписки по тарифам:\n{plans_lines}\n\n"
        f"💰 <b>Пополнения и покупки</b>\n"
        f"Покупок подписок: <b>{st['buys_count']}</b> на <b>{fmt_money(st['buys_sum'])} ₽</b>\n"
        f"Пополнений баланса: <b>{st['topups_count']}</b> на <b>{fmt_money(st['topups_sum'])} ₽</b>",
        kb.as_markup(),
    )


@router.callback_query(F.data == "adm:promo_stats")
async def admin_promo_stats(callback: CallbackQuery):
    await sync_promo_redemptions()
    st = await get_promo_stats()
    await callback.answer()

    lines = [
        "🎁 <b>Статистика по промокодам</b>\n",
        f"Всего кодов: <b>{st['total_codes']}</b> "
        f"(активных: <b>{st['active_codes']}</b>)\n"
        f"✅ Оплачено использований: <b>{st['paid_uses']}</b>\n"
        f"⏳ Ожидают оплаты: <b>{st['pending_uses']}</b>\n"
        f"❌ Отменено/не оплачено: <b>{st['failed_uses']}</b>\n"
        f"👥 Уникальных пользователей: <b>{st['unique_users']}</b>\n"
        f"💰 Выручка по промокодам: <b>{fmt_money(st['revenue'])} ₽</b>",
    ]

    promos = st["promos"]
    if not promos:
        lines.append("\nПромокодов пока нет.")
    else:
        lines.append("\n📋 <b>По промокодам</b>")
        shown = 0
        for p in promos:
            if shown >= 15 or sum(len(x) for x in lines) > 3200:
                break
            kind = PROMO_KINDS.get(p["kind"], p["kind"])
            if p["kind"] == "percent":
                kind += f" {fmt_money(p['value'])}%"
            elif p["kind"] == "fixed":
                kind += f" {fmt_money(p['value'])} ₽"
            limit = "∞" if not p["max_uses"] else str(p["max_uses"])
            mark = "✅" if p["is_active"] else "⏸"
            item = (
                f"\n{mark} <b>{p['code']}</b> — {kind}\n"
                f"   Оплачено: <b>{p['paid']}</b> / {limit} · "
                f"резерв: {p['pending']} · отменено: {p['failed']}\n"
                f"   Выручка: <b>{fmt_money(p['revenue'])} ₽</b> · "
                f"пользователей: <b>{p['unique_users']}</b>"
            )
            if p["last_used_at"]:
                last_at = p["last_used_at"]
                if isinstance(last_at, str):
                    try:
                        last_at = datetime.fromisoformat(last_at)
                    except ValueError:
                        last_at = None
                if last_at:
                    item += f"\n   Последнее использование: {last_at:%d.%m.%Y %H:%M}"
            lines.append(item)
            shown += 1
        if len(promos) > shown:
            lines.append(f"\n…и ещё {len(promos) - shown} промокодов")

    kb = InlineKeyboardBuilder()
    kb.button(text="⬅️ К статистике", callback_data="adm:stats")
    kb.adjust(1)
    await _render(callback.message, "\n".join(lines), kb.as_markup())


# ========= ПЛАТЁЖНЫЕ СИСТЕМЫ =========
PAYMENT_PROVIDER_TITLES = {"platega": "Platega", "rollypay": "Rollypay"}


def _payment_env_status() -> dict[str, bool]:
    return {
        "platega": bool(platega_configured()),
        "rollypay": bool(rollypay_configured()),
    }


async def _render_payments(msg: Message):
    s = await get_settings()
    configured = _payment_env_status()
    lines = []
    for pid, title in PAYMENT_PROVIDER_TITLES.items():
        default = pid == "platega"
        flag = bool(getattr(s, f"{pid}_enabled", default))
        keys = "✅ ключи заданы" if configured.get(pid) else "⚠️ ключи не заданы в .env"
        active = flag and configured.get(pid)
        lines.append(
            f"{'✅' if flag else '❌'} <b>{title}</b> — флаг: "
            f"{'вкл' if flag else 'выкл'} · {keys} · "
            f"{'🟢 активен' if active else '⚪ не работает'}"
        )
    await _render(
        msg,
        "💳 <b>Платёжные системы</b>\n\n"
        + "\n".join(lines)
        + "\n\nШлюз работает, только если флаг включён и ключи заданы в .env.\n"
        "Нажмите на шлюз, чтобы переключить флаг.\n"
        "Оба шлюза одновременно выключить нельзя.",
        payments_admin_kb(s, configured),
    )


@router.callback_query(F.data == "adm:payments")
async def admin_payments(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.answer()
    await _render_payments(callback.message)


@router.callback_query(F.data.startswith("adm:pay:toggle:"))
async def admin_payments_toggle(callback: CallbackQuery):
    provider = callback.data.rsplit(":", 1)[-1]
    if provider not in PAYMENT_PROVIDER_TITLES:
        await callback.answer("Неизвестный шлюз", show_alert=True)
        return

    other = "rollypay" if provider == "platega" else "platega"
    configured = _payment_env_status()
    title = PAYMENT_PROVIDER_TITLES[provider]

    async with SessionMaker() as session:
        s = await session.get(Settings, 1)
        if not s:
            await callback.answer("Настройки не найдены", show_alert=True)
            return
        current = bool(getattr(s, f"{provider}_enabled", provider == "platega"))
        new_value = not current
        other_on = bool(getattr(s, f"{other}_enabled", other == "platega"))

        if not new_value and not other_on:
            await callback.answer("Нельзя отключить оба шлюза", show_alert=True)
            return
        if new_value and not configured.get(provider):
            await callback.answer(
                f"Ключи {title} не заданы в .env — включить шлюз нельзя",
                show_alert=True,
            )
            return

        setattr(s, f"{provider}_enabled", new_value)
        await session.commit()

    await callback.answer(f"{title}: {'включён' if new_value else 'выключен'}")
    await _render_payments(callback.message)


# ========= ПОЛЬЗОВАТЕЛИ И ПОДПИСКИ =========
@router.callback_query(F.data.in_({"adm:users", "usr:menu"}))
async def users_menu(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.answer()
    await _render(callback.message, "👥 <b>Пользователи и подписки</b>", users_menu_kb())


@router.callback_query(F.data == "usr:list")
async def users_list(callback: CallbackQuery):
    async with SessionMaker() as session:
        users = (await session.scalars(
            select(User).order_by(User.created_at.desc()).limit(10)
        )).all()

    await callback.answer()
    if not users:
        await _render(callback.message, "📋 Пока пусто.", users_menu_kb())
        return

    text = "\n".join(
        f"👤 <code>{u.id}</code> — @{u.username or '—'} — {u.created_at:%d.%m.%y}"
        for u in users
    )
    kb = InlineKeyboardBuilder()
    for u in users:
        kb.button(text=f"👤 @{u.username or u.id}", callback_data=f"usr:card:{u.id}")
    kb.button(text="⬅️ Назад", callback_data="usr:menu")
    kb.adjust(1)
    await _render(callback.message, f"📋 <b>Последние юзеры:</b>\n\n{text}", kb.as_markup())


async def _user_card_text(u: User) -> str:
    now = _utcnow()
    async with SessionMaker() as session:
        sub = await session.scalar(
            select(Subscription)
            .where(Subscription.user_id == u.id, Subscription.expires_at > now)
            .order_by(Subscription.expires_at.desc())
        )
        paid = await session.scalar(
            select(func.coalesce(func.sum(Payment.amount), 0)).where(Payment.user_id == u.id)
        ) or 0

    if sub:
        meta = await latest_paid_meta(u.id)
        plan_id = str(meta.get("plan_id") or "").upper()
        tariff = await get_miniapp_tariff(plan_id) if plan_id else None
        p = await get_plan(sub.plan)
        name = tariff.name if tariff else (p.name if p else sub.plan)
        sub_line = f"{name}, до {sub.expires_at:%d.%m.%Y} · {sub.devices} устр."
    else:
        sub_line = "нет"

    return (
        f"👤 <code>{u.id}</code> — @{u.username or '—'}\n"
        f"📅 Регистрация: <b>{u.created_at:%d.%m.%Y}</b>\n"
        f"💎 Подписка: <b>{sub_line}</b>\n"
        f"💰 Платежей на: <b>{fmt_money(float(paid))} ₽</b>\n"
        f"{'🚫 ЗАБАНЕН' if u.is_banned else '✅ Активен'}"
    )


@router.callback_query(F.data.startswith("usr:card:"))
async def users_card(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    uid = int(callback.data.split(":")[2])
    async with SessionMaker() as session:
        u = await session.get(User, uid)
    if not u:
        await callback.answer("❌ Не найден", show_alert=True)
        return
    await callback.answer()
    await _render(callback.message, await _user_card_text(u), user_card_kb(u.id, u.is_banned))


@router.callback_query(F.data == "usr:search")
async def users_search(callback: CallbackQuery, state: FSMContext):
    await state.set_state(UserStates.search)
    await callback.answer()
    await callback.message.answer(
        "🔍 Отправь <b>ID</b> юзера или его <b>@username</b>." + CANCEL_HINT,
        reply_markup=back_kb("usr:menu"),
    )


@router.message(UserStates.search)
async def users_search_do(message: Message, state: FSMContext):
    query = (message.text or "").strip().lstrip("@")
    if query == "-":
        await state.clear()
        try:
            await message.delete()
        except Exception:
            pass
        await message.answer("👥 <b>Пользователи и подписки</b>", reply_markup=users_menu_kb())
        return

    async with SessionMaker() as session:
        u = await session.get(User, int(query)) if query.isdigit() else None
        if not u:
            u = await session.scalar(select(User).where(User.username == query))
    await state.clear()
    try:
        await message.delete()
    except Exception:
        pass
    if not u:
        await message.answer("❌ Не найден.", reply_markup=users_menu_kb())
        return
    await message.answer(await _user_card_text(u), reply_markup=user_card_kb(u.id, u.is_banned))


# ========= ВЫДАЧА ПОДПИСКИ ВРУЧНУЮ =========
# Тарифы те же, что в мини-приложении: LITE / BASIC / PRO / ULTRA / CUSTOM,
# сроки 1/3/6/12 месяцев, скидки и сборка CUSTOM считаются по pricing.py.
GRANT_DAYS = {1: 30, 3: 90, 6: 180, 12: 365}


def _grant_step_label(step: dict) -> str:
    gb = step.get("gb")
    if gb is None:
        return "∞"
    if int(gb) >= 1024:
        return "1 ТБ"
    return f"{int(gb)} ГБ"


def _grant_price_range(t):
    if t.key == "CUSTOM":
        return custom_range(t)
    monthly = float(t.monthly_price or 0)
    return monthly, monthly


def _grant_tariff_kb(tariffs, uid: int):
    kb = InlineKeyboardBuilder()
    for t in tariffs:
        if t.key == "CUSTOM":
            low, high = custom_range(t)
            label = f"🧩 CUSTOM — {fmt_money(low)}–{fmt_money(high)} ₽/мес"
        else:
            label = (
                f"💎 {t.name} — {fmt_money(float(t.monthly_price))} ₽/мес · "
                f"{t.devices} устр."
            )
        kb.button(text=label, callback_data=f"usr:g:tier:{t.key}")
    kb.button(text="❌ Отмена", callback_data=f"usr:card:{uid}")
    kb.adjust(1)
    return kb.as_markup()


def _grant_tariff_text(t) -> str:
    monthly = float(t.monthly_price or 0)
    return (
        f"💎 <b>{t.name}</b> — {fmt_money(monthly)} ₽/мес\n\n"
        f"📶 Трафик: <b>{_traffic_label(t.base_gb)}</b>\n"
        f"📡 Выделенный канал: <b>{_lte_label(t.lte_gb)}</b>\n"
        f"💻 Устройств: <b>{t.devices}</b>\n"
        f"🌍 Серверов: <b>{t.servers}</b>\n\n"
        "Выбери срок подписки:"
    )


def _grant_custom_values(data: dict, t) -> tuple[int, int, int]:
    traffic = traffic_steps(t)
    lte = lte_steps(t)
    traffic_idx = min(max(0, int(data.get("traffic_idx", 0))), len(traffic) - 1)
    lte_idx = min(max(0, int(data.get("lte_idx", 0))), len(lte) - 1)
    devices = min(max(1, int(data.get("devices", 1))), max(1, int(t.devices or 1)))
    return traffic_idx, lte_idx, devices


def _grant_custom_text(t, traffic_idx: int, lte_idx: int, devices: int) -> str:
    traffic = traffic_steps(t)[traffic_idx]
    lte = lte_steps(t)[lte_idx]
    monthly = custom_monthly(t, traffic_idx, lte_idx, devices)
    return (
        "🧩 <b>Сборка CUSTOM</b>\n\n"
        f"📶 Трафик: <b>{_grant_step_label(traffic)}</b>\n"
        f"📡 Выделенный канал: <b>{_grant_step_label(lte)}</b>\n"
        f"💻 Устройств: <b>{devices}</b>\n\n"
        f"Итого: <b>{fmt_money(monthly)} ₽/мес</b>\n\n"
        "<i>Настрой параметры и выбери срок.</i>"
    )


def _grant_custom_kb(t, traffic_idx: int, lte_idx: int, devices: int, uid: int):
    traffic = traffic_steps(t)
    lte = lte_steps(t)
    next_traffic = (traffic_idx + 1) % len(traffic)
    next_lte = (lte_idx + 1) % len(lte)
    kb = InlineKeyboardBuilder()
    kb.button(
        text=f"📶 Трафик: {_grant_step_label(traffic[traffic_idx])} ▸",
        callback_data=f"usr:g:c:traffic:{next_traffic}",
    )
    kb.button(
        text=f"📡 Выделенный канал: {_grant_step_label(lte[lte_idx])} ▸",
        callback_data=f"usr:g:c:lte:{next_lte}",
    )
    kb.button(text="➖", callback_data=f"usr:g:c:dev:{max(1, devices - 1)}")
    kb.button(text=f"💻 {devices} устр.", callback_data="usr:g:noop")
    kb.button(
        text="➕",
        callback_data=f"usr:g:c:dev:{min(max(1, int(t.devices or 1)), devices + 1)}",
    )
    kb.button(text="Дальше: срок →", callback_data="usr:g:next")
    kb.button(text="↩️ Другой тариф", callback_data="usr:g:tiers")
    kb.button(text="❌ Отмена", callback_data=f"usr:card:{uid}")
    kb.adjust(1, 1, 3, 1, 1, 1)
    return kb.as_markup()


def _grant_duration_kb(t, monthly: float, uid: int):
    kb = InlineKeyboardBuilder()
    price_range = _grant_price_range(t)
    for months in MONTHS:
        p = price_breakdown(monthly, t.key, months, price_range)
        label = f"{months_label(months)} — {fmt_money(p['total'])} ₽"
        if p["benefit"]:
            label += f" · выгода {fmt_money(p['benefit'])} ₽"
        kb.button(text=label, callback_data=f"usr:g:dur:{months}")
    kb.button(text="↩️ Другой тариф", callback_data="usr:g:tiers")
    kb.button(text="❌ Отмена", callback_data=f"usr:card:{uid}")
    kb.adjust(1)
    return kb.as_markup()


async def _render_grant_tariffs(message: Message, uid: int, data: dict | None = None):
    tariffs = await get_miniapp_tariffs(only_active=True)
    if not tariffs:
        await _render(
            message,
            "⚠️ Нет активных тарифов. Включи хотя бы один в кастомизации.",
            back_kb(f"usr:card:{uid}"),
        )
        return
    await _render(
        message,
        f"🎁 <b>Выдача подписки</b>\n\n"
        f"👤 Юзер: <code>{uid}</code>\n"
        "Выбери тариф — как в мини-приложении:",
        _grant_tariff_kb(tariffs, uid),
    )


@router.callback_query(F.data.startswith("usr:grant:"))
async def grant_start(callback: CallbackQuery, state: FSMContext):
    uid = int(callback.data.split(":")[2])
    await state.set_state(UserStates.grant)
    await state.update_data(uid=uid, tier=None)
    await callback.answer()
    await _render_grant_tariffs(callback.message, uid)


@router.callback_query(UserStates.grant, F.data == "usr:g:noop")
async def grant_noop(callback: CallbackQuery):
    await callback.answer()


@router.callback_query(UserStates.grant, F.data == "usr:g:tiers")
async def grant_tiers(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    uid = data.get("uid")
    if not uid:
        await callback.answer("Начни выдачу заново из карточки юзера", show_alert=True)
        return
    await callback.answer()
    await _render_grant_tariffs(callback.message, int(uid))


@router.callback_query(UserStates.grant, F.data.startswith("usr:g:tier:"))
async def grant_tier(callback: CallbackQuery, state: FSMContext):
    key = callback.data.split(":")[3]
    t = await get_miniapp_tariff(key)
    if not t or not t.is_active:
        await callback.answer("❌ Тариф недоступен", show_alert=True)
        return
    data = await state.get_data()
    uid = int(data.get("uid") or 0)
    if not uid:
        await callback.answer("Начни выдачу заново из карточки юзера", show_alert=True)
        return
    await callback.answer()

    if key == "CUSTOM":
        await state.update_data(
            tier=key, traffic_idx=0, lte_idx=0, devices=1,
            monthly=None, traffic_gb=None, lte_gb=None,
        )
    else:
        monthly = float(t.monthly_price or 0)
        await state.update_data(
            tier=key,
            monthly=monthly,
            devices=int(t.devices or 1),
            traffic_gb=t.base_gb,
            lte_gb=t.lte_gb,
        )
        await _render(
            callback.message,
            f"🎁 <b>Выдача подписки</b> · юзер <code>{uid}</code>\n\n"
            + _grant_tariff_text(t),
            _grant_duration_kb(t, monthly, uid),
        )
        return

    traffic_idx, lte_idx, devices = _grant_custom_values(await state.get_data(), t)
    await _render(
        callback.message,
        f"🎁 <b>Выдача подписки</b> · юзер <code>{uid}</code>\n\n"
        + _grant_custom_text(t, traffic_idx, lte_idx, devices),
        _grant_custom_kb(t, traffic_idx, lte_idx, devices, uid),
    )


@router.callback_query(UserStates.grant, F.data.startswith("usr:g:c:"))
async def grant_custom(callback: CallbackQuery, state: FSMContext):
    parts = callback.data.split(":")
    action = parts[3]
    data = await state.get_data()
    uid = int(data.get("uid") or 0)
    t = await get_miniapp_tariff(data.get("tier", ""))
    if not t or t.key != "CUSTOM" or not uid:
        await callback.answer("⚠️ Начни выдачу заново", show_alert=True)
        return
    traffic_idx, lte_idx, devices = _grant_custom_values(data, t)

    if action == "traffic":
        traffic_idx = min(max(0, int(parts[4])), len(traffic_steps(t)) - 1)
    elif action == "lte":
        lte_idx = min(max(0, int(parts[4])), len(lte_steps(t)) - 1)
    elif action == "dev":
        devices = min(max(1, int(parts[4])), max(1, int(t.devices or 1)))

    await state.update_data(
        traffic_idx=traffic_idx, lte_idx=lte_idx, devices=devices,
    )
    await callback.answer()
    await _render(
        callback.message,
        f"🎁 <b>Выдача подписки</b> · юзер <code>{uid}</code>\n\n"
        + _grant_custom_text(t, traffic_idx, lte_idx, devices),
        _grant_custom_kb(t, traffic_idx, lte_idx, devices, uid),
    )


@router.callback_query(UserStates.grant, F.data == "usr:g:next")
async def grant_custom_next(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    uid = int(data.get("uid") or 0)
    t = await get_miniapp_tariff(data.get("tier", ""))
    if not t or t.key != "CUSTOM" or not uid:
        await callback.answer("⚠️ Начни выдачу заново", show_alert=True)
        return
    traffic_idx, lte_idx, devices = _grant_custom_values(data, t)
    traffic = traffic_steps(t)[traffic_idx]
    lte = lte_steps(t)[lte_idx]
    monthly = custom_monthly(t, traffic_idx, lte_idx, devices)
    await state.update_data(
        monthly=monthly,
        devices=devices,
        traffic_gb=traffic["gb"],
        lte_gb=lte["gb"],
    )
    await callback.answer()
    await _render(
        callback.message,
        f"🎁 <b>Выдача подписки</b> · юзер <code>{uid}</code>\n\n"
        f"🧩 <b>CUSTOM</b> — {fmt_money(monthly)} ₽/мес\n\n"
        f"📶 {_grant_step_label(traffic)} · "
        f"📡 Выделенный канал {_grant_step_label(lte)} · "
        f"💻 {devices} устр.\n\n"
        "Выбери срок подписки:",
        _grant_duration_kb(t, monthly, uid),
    )


@router.callback_query(UserStates.grant, F.data.startswith("usr:g:dur:"))
async def grant_apply(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    uid = int(data.get("uid") or 0)
    t = await get_miniapp_tariff(data.get("tier", ""))
    if not t or not uid:
        await callback.answer("⚠️ Начни выдачу заново", show_alert=True)
        return

    months = int(callback.data.split(":")[3])
    if months not in MONTHS:
        await callback.answer("❌ Неверный срок", show_alert=True)
        return

    plan_key = months_key(months)
    plan = await get_plan(plan_key)
    days = plan.days if plan and plan.days > 0 else GRANT_DAYS.get(months, 30)
    devices = int(data.get("devices") or t.devices or 1)
    traffic_gb = data.get("traffic_gb", t.base_gb)
    lte_gb = data.get("lte_gb", t.lte_gb)
    now = _utcnow()

    async with SessionMaker() as session:
        current = await session.scalar(
            select(Subscription)
            .where(
                Subscription.user_id == uid,
                Subscription.status != "cancelled",
                Subscription.expires_at > now,
            )
            .order_by(Subscription.expires_at.desc())
        )
        base = current.expires_at if current else now
        expires = base + timedelta(days=days)

        sub = Subscription(
            user_id=uid,
            plan=plan_key,
            status="active",
            devices=devices,
            created_at=now,
            started_at=now,
            expires_at=expires,
        )
        session.add(sub)
        await session.flush()

        # Пишем paid-платёж с той же meta, что и покупка в мини-приложении:
        # по ней мини-апп показывает тариф/трафик и синхронизирует Remnawave.
        meta = {
            "plan_key": plan_key,
            "plan_id": t.key,
            "months": months,
            "devices": devices,
            "traffic_gb": traffic_gb,
            "lte_gb": lte_gb,
            "source": "bot_admin",
            "granted_by": callback.from_user.id,
        }
        payment = Payment(
            user_id=uid,
            amount=0,
            kind="subscription",
            order_id=uuid.uuid4().hex,
            provider="admin",
            status="paid",
            meta=json.dumps(meta, ensure_ascii=False),
            created_at=now,
        )
        session.add(payment)
        await session.flush()

        # Ручная выдача не должна слать юзеру/владельцу уведомление «оплата
        # получена» — воркер выбирает все paid-платежи из payments.
        session.add(NotificationLog(
            key=f"payment_paid:{payment.id}"[:160],
            kind="payment_paid",
            user_id=uid,
        ))
        session.add(NotificationLog(
            key=f"subscription:{sub.id}"[:160],
            kind="subscription",
            user_id=uid,
        ))
        await session.commit()

    await state.clear()
    await callback.answer("✅ Выдано")

    traffic = _traffic_label(traffic_gb)
    lte_line = f"\n📡 Выделенный канал: <b>{lte_gb} ГБ</b>" if lte_gb else ""
    stacked = "\n<i>Срок добавлен к текущей подписке.</i>" if current else ""
    kb = InlineKeyboardBuilder()
    kb.button(text="👤 К пользователю", callback_data=f"usr:card:{uid}")
    kb.button(text="👥 К списку", callback_data="usr:menu")
    kb.adjust(1)
    await _render(
        callback.message,
        (
            "✅ <b>Подписка выдана</b>\n\n"
            f"👤 Юзер: <code>{uid}</code>\n"
            f"💎 Тариф: <b>{t.name}</b>\n"
            f"⏰ Срок: <b>{months_label(months)}</b>\n"
            f"💻 Устройств: <b>{devices}</b>\n"
            f"📶 Трафик: <b>{traffic}</b>{lte_line}\n"
            f"📅 Действует до: <b>{expires:%d.%m.%Y}</b>"
            f"{stacked}"
        ),
        kb.as_markup(),
    )


@router.callback_query(F.data.startswith("usr:ban:"))
async def ban_toggle(callback: CallbackQuery):
    uid = int(callback.data.split(":")[2])
    async with SessionMaker() as session:
        u = await session.get(User, uid)
        if not u:
            await callback.answer("❌ Не найден", show_alert=True)
            return
        u.is_banned = not u.is_banned
        await session.commit()
        banned = u.is_banned
    await callback.answer("🚫 Забанен" if banned else "✅ Разбанен", show_alert=True)
    await _render(callback.message, await _user_card_text(u), user_card_kb(uid, banned))


# ========= КАСТОМИЗАЦИЯ =========
async def _render_custom(msg: Message):
    s = await get_settings()
    tariffs = await get_miniapp_tariffs()
    prices_lines = "\n".join(
        f"• {t.name} — {fmt_money(float(t.monthly_price))}₽/мес · {t.devices} устр."
        for t in tariffs
    ) or "• —"
    trial = f"включена, {s.trial_days} дн. · бесплатно" if s.trial_enabled else "выключена"
    site_line = "✅ показывается клиентам" if getattr(s, "site_enabled", True) else "❌ скрыт от клиентов"
    payments_line = (
        f"Platega {'✅' if getattr(s, 'platega_enabled', True) else '❌'} · "
        f"Rollypay {'✅' if getattr(s, 'rollypay_enabled', False) else '❌'}"
    )
    if getattr(s, "emoji_enabled", False):
        emoji_line = f"✅ {s.emoji_pack_name or 'включён'}"
    else:
        emoji_line = "❌ выключен"
    await _render(
        msg,
        f"⚙️ <b>Кастомизация (конфиг)</b>\n\n"
        f"✏️ Название: <b>{s.bot_name}</b>\n"
        f"🛒 Тарифы (бот и мини-апп):\n{prices_lines}\n"
        f"📱 Устройство: <b>{fmt_money(float(s.device_price_month))}₽/мес</b> · "
        f"<b>{fmt_money(float(s.device_price_day))}₽/день</b>\n"
        f"🌐 Сайт: <b>{site_line}</b>\n"
        f"💳 Платёжные системы: <b>{payments_line}</b>\n"
        f"😀 Эмодзи-пак: <b>{emoji_line}</b>\n"
        f"📢 Канал: <b>{s.channel_url or '—'}</b>\n"
        f"👨‍💻 Поддержка: <b>{s.support_url or '—'}</b>\n"
        f"🔔 Уведомления: <b>{('ID ' + s.logs_channel) if s.logs_channel else 'Личные сообщения'}</b>\n"
        f"🕒 Часовой пояс: <b>{s.timezone_offset}</b>\n"
        f"🎁 Пробная подписка: <b>{trial}</b>",
        custom_menu_kb(s),
    )


@router.callback_query(F.data.in_({"adm:custom", "cus:back"}))
async def admin_custom(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.answer()
    await _render_custom(callback.message)


@router.callback_query(F.data == "cus:stub")
async def cus_stub(callback: CallbackQuery):
    await callback.answer("🚧 Раздел в разработке", show_alert=True)


async def _prompt(callback: CallbackQuery, state: FSMContext, new_state, text: str):
    await state.set_state(new_state)
    await callback.answer()
    await callback.message.answer(text + CANCEL_HINT, reply_markup=back_kb("cus:back"))


@router.callback_query(F.data == "cus:name")
async def cus_name(callback: CallbackQuery, state: FSMContext):
    await _prompt(callback, state, CustomStates.name, "✏️ Отправь новое название бота:")


@router.callback_query(F.data == "cus:locations")
async def cus_locations(callback: CallbackQuery, state: FSMContext):
    await _prompt(
        callback, state, CustomStates.locations,
        "🌎 Отправь локации — каждая с новой строки:\n\n"
        "<code>⚡ Быстрый | АВТО\n🌍 Остальные | АВТО\n📱 Мобильный | АВТО</code>",
    )


@router.callback_query(F.data == "cus:photo")
async def cus_photo(callback: CallbackQuery, state: FSMContext):
    await state.set_state(CustomStates.photo)
    await callback.answer()
    s = await get_settings()
    has_photo = bool(s.main_menu_photo_id)
    kb = InlineKeyboardBuilder()
    if has_photo:
        kb.button(text="🗑 Удалить фото", callback_data="cus:photo:clear")
    kb.button(text="⬅️ Назад", callback_data="cus:back")
    kb.adjust(1)
    await callback.message.answer(
        (
            "🖼 <b>Картинка главного меню</b>\n\n"
            "Отправь фото следующим сообщением — оно появится в /start.\n"
            + ("Сейчас фото установлено." if has_photo else "Сейчас фото не установлено.")
        )
        + CANCEL_HINT,
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data == "cus:photo:clear")
async def cus_photo_clear(callback: CallbackQuery, state: FSMContext):
    async with SessionMaker() as session:
        s = await session.get(Settings, 1)
        s.main_menu_photo_id = None
        await session.commit()
    await state.clear()
    await callback.answer("🗑 Фото удалено")
    await _render_custom(callback.message)


# ---- название / локации / фото ----
@router.message(CustomStates.name, F.text)
async def save_name(message: Message, state: FSMContext):
    if message.text.strip() == "-":
        await state.clear()
        return await _after_cancel_input(message)
    async with SessionMaker() as session:
        s = await session.get(Settings, 1)
        s.bot_name = message.text.strip()[:64]
        await session.commit()
        saved = s.bot_name
    await state.clear()
    await _delete_and_confirm(message, f"✅ Название сохранено: <b>{saved}</b>")


@router.message(CustomStates.locations, F.text)
async def save_locations(message: Message, state: FSMContext):
    if message.text.strip() == "-":
        await state.clear()
        return await _after_cancel_input(message)
    async with SessionMaker() as session:
        s = await session.get(Settings, 1)
        s.locations = message.text.strip()
        await session.commit()
        count = len(s.locations.splitlines())
    await state.clear()
    await _delete_and_confirm(message, f"✅ Локации сохранены ({count} шт.)")


@router.message(CustomStates.photo, F.photo)
async def save_photo(message: Message, state: FSMContext):
    file_id = message.photo[-1].file_id
    async with SessionMaker() as session:
        s = await session.get(Settings, 1)
        s.main_menu_photo_id = file_id
        await session.commit()
    await state.clear()
    await _delete_and_confirm(message, "✅ Фото сохранено, проверь /start")


@router.message(CustomStates.photo, F.text == "-")
async def cus_photo_cancel(message: Message, state: FSMContext):
    await state.clear()
    await _after_cancel_input(message)


@router.message(CustomStates.photo)
async def cus_photo_wrong(message: Message):
    await message.answer(
        "⚠️ Нужно именно фото. Отправь картинку как фото (не файлом) "
        "или нажми «Назад»." + CANCEL_HINT
    )


# ---- ЦЕНЫ ----
def _prices_overview(plans, s: Settings) -> str:
    mins = "\n".join(
        f"• {await_plan_name(key)} — {fmt_money(price)}₽"
        for key, price in MIN_PRICES.items()
    )
    return (
        f"💰 <b>Выберите тариф для изменения цены</b>\n\n"
        f"<b>Минимальные суммы:</b>\n"
        f"• 1 месяц — {fmt_money(MIN_PRICES['1m'])}₽\n"
        f"• 3 месяца — {fmt_money(MIN_PRICES['3m'])}₽\n"
        f"• 6 месяцев — {fmt_money(MIN_PRICES['6m'])}₽\n"
        f"• 1 год — {fmt_money(MIN_PRICES['12m'])}₽\n"
        f"• Устройство при покупке/продлении — "
        f"{fmt_money(MIN_PRICES.get('dev_month', 0))}₽/мес (сейчас: {fmt_money(float(s.device_price_month))}₽)\n"
        f"• Устройство при добавлении к активной — "
        f"{fmt_money(MIN_PRICES.get('dev_day', 0))}₽/день (сейчас: {fmt_money(float(s.device_price_day))}₽)"
    )


async def _plan_name(key: str) -> str:
    p = await get_plan(key)
    return p.name if p else key


@router.callback_query(F.data == "cus:prices")
async def cus_prices(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    plans = [p for p in await get_plans() if p.key in MIN_PRICES]
    s = await get_settings()
    mins = (
        f"<b>Минимальные суммы:</b>\n"
        f"• 1 месяц — {fmt_money(MIN_PRICES['1m'])}₽\n"
        f"• 3 месяца — {fmt_money(MIN_PRICES['3m'])}₽\n"
        f"• 6 месяцев — {fmt_money(MIN_PRICES['6m'])}₽\n"
        f"• 1 год — {fmt_money(MIN_PRICES['12m'])}₽\n"
        f"• Устройство при покупке/продлении — {fmt_money(float(s.device_price_month))}₽/мес\n"
        f"• Устройство при добавлении к активной — {fmt_money(float(s.device_price_day))}₽/день"
    )
    await callback.answer()
    await _render(
        callback.message,
        f"💰 <b>Выберите тариф для изменения цены</b>\n\n{mins}",
        prices_menu_kb(plans),
    )


@router.callback_query(F.data.startswith("cus:price:"))
async def cus_price(callback: CallbackQuery, state: FSMContext):
    key = callback.data.split(":")[2]

    if key == "dev_month":
        s = await get_settings()
        await state.set_state(CustomStates.price)
        await state.update_data(kind="dev_month")
        await callback.answer()
        await callback.message.answer(
            f"📱 <b>Устройство при покупке/продлении</b>.\n"
            f"Сейчас: <b>{fmt_money(float(s.device_price_month))}₽/мес</b>.\n"
            f"Отправь новую цену в рублях за месяц:" + CANCEL_HINT,
            reply_markup=back_kb("cus:back"),
        )
        return
    if key == "dev_day":
        s = await get_settings()
        await state.set_state(CustomStates.price)
        await state.update_data(kind="dev_day")
        await callback.answer()
        await callback.message.answer(
            f"➕ <b>Устройство при добавлении к активной подписке</b>.\n"
            f"Сейчас: <b>{fmt_money(float(s.device_price_day))}₽/день</b>.\n"
            f"Отправь новую цену в рублях за день:" + CANCEL_HINT,
            reply_markup=back_kb("cus:back"),
        )
        return

    plan = await get_plan(key)
    if not plan:
        await callback.answer("❌ Тариф не найден", show_alert=True)
        return
    min_p = MIN_PRICES.get(key, 0)
    await state.set_state(CustomStates.price)
    await state.update_data(kind="plan", plan_key=key)
    await callback.answer()
    await callback.message.answer(
        f"💰 Тариф <b>{plan.name}</b>.\n"
        f"Минимальная цена: <b>{fmt_money(min_p)}₽</b>.\n"
        f"Отправь новую цену (просто число, например <code>{min_p}</code>):" + CANCEL_HINT,
        reply_markup=back_kb("cus:back"),
    )


@router.message(CustomStates.price, F.text)
async def save_price(message: Message, state: FSMContext):
    raw = message.text.strip().replace("₽", "").replace(" ", "")
    if raw == "-":
        await state.clear()
        try:
            await message.delete()
        except Exception:
            pass
        return await _after_cancel_input(message)
    if not raw.replace(".", "", 1).isdigit():
        await message.answer("⚠️ Нужна цена числом, например <code>250</code>. Попробуй ещё раз:")
        return
    value = float(raw)

    data = await state.get_data()
    kind = data.get("kind")

    if kind == "dev_month":
        async with SessionMaker() as session:
            s = await session.get(Settings, 1)
            s.device_price_month = value
            await session.commit()
        label = f"📱 Устройство при покупке/продлении: <b>{fmt_money(value)}₽/мес</b>"
    elif kind == "dev_day":
        async with SessionMaker() as session:
            s = await session.get(Settings, 1)
            s.device_price_day = value
            await session.commit()
        label = f"➕ Устройство при добавлении к активной: <b>{fmt_money(value)}₽/день</b>"
    else:
        key = data["plan_key"]
        min_p = MIN_PRICES.get(key, 0)
        if value < min_p:
            await message.answer(
                f"⚠️ Минимальная цена для этого тарифа — <b>{fmt_money(min_p)}₽</b>.\nПопробуй ещё раз:"
            )
            return
        async with SessionMaker() as session:
            p = await session.get(Plan, key)
            p.price = value
            await session.commit()
            label = f"✅ Цена обновлена: <b>{p.name}</b> — <b>{fmt_money(value)}₽</b>"

    await state.clear()
    await _delete_and_confirm(message, label)


# ---- ТАРИФЫ МИНИ-ПРИЛОЖЕНИЯ ----
def _traffic_label(base_gb: int | None) -> str:
    return "∞" if base_gb is None else f"{base_gb} ГБ"


def _lte_label(lte_gb: int | None) -> str:
    return "нет" if lte_gb is None else f"{lte_gb} ГБ"


def _ma_card_text(t) -> str:
    return (
        f"🛒 <b>Тариф {t.key}</b>\n\n"
        f"💰 Цена: <b>{fmt_money(float(t.monthly_price))} ₽/мес</b>\n"
        f"📊 Базовый трафик: <b>{_traffic_label(t.base_gb)}</b>\n"
        f"📡 Выделенный канал: <b>{_lte_label(t.lte_gb)}</b>\n"
        f"💻 Устройств: <b>{t.devices}</b>\n"
        f"🌍 Серверов: <b>{t.servers}</b>"
        + (
            f"\n➕ Доплата за устройство: <b>{fmt_money(float(t.device_price))} ₽/мес</b>"
            if t.key == "CUSTOM" else ""
        )
        + f"\n\nСтатус: <b>{'включён' if t.is_active else 'выключен'}</b>"
    )


def _ma_card_kb(t):
    kb = InlineKeyboardBuilder()
    kb.button(text=f"💰 Цена: {fmt_money(float(t.monthly_price))} ₽", callback_data=f"cus:ma:edit:{t.key}:price")
    kb.button(text=f"📊 Базовый: {_traffic_label(t.base_gb)}", callback_data=f"cus:ma:edit:{t.key}:base")
    kb.button(text=f"📡 Выделенный канал: {_lte_label(t.lte_gb)}", callback_data=f"cus:ma:edit:{t.key}:lte")
    kb.button(text=f"💻 Устройства: {t.devices}", callback_data=f"cus:ma:edit:{t.key}:devices")
    kb.button(text=f"🌍 Серверы: {t.servers}", callback_data=f"cus:ma:edit:{t.key}:servers")
    if t.key == "CUSTOM":
        kb.button(
            text=f"➕ Доплата за устройство: {fmt_money(float(t.device_price))} ₽",
            callback_data=f"cus:ma:edit:{t.key}:device_price",
        )
    kb.button(text="⬅️ К списку", callback_data="cus:ma")
    kb.adjust(1)
    return kb.as_markup()


@router.callback_query(F.data == "cus:ma")
async def cus_ma(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    tariffs = await get_miniapp_tariffs()
    lines = []
    for t in tariffs:
        lte = "" if t.lte_gb is None else f" + {t.lte_gb} ГБ канала"
        lines.append(
            f"{'✅' if t.is_active else '⏸'} <b>{t.key}</b> — {fmt_money(float(t.monthly_price))} ₽/мес · "
            f"{_traffic_label(t.base_gb)}{lte} · {t.devices} устр."
        )
    kb = InlineKeyboardBuilder()
    for t in tariffs:
        kb.button(text=f"{'✅' if t.is_active else '⏸'} {t.key}", callback_data=f"cus:ma:t:{t.key}")
    kb.button(text="⬅️ Назад", callback_data="cus:back")
    kb.adjust(1)
    await callback.answer()
    await _render(
        callback.message,
        "🛒 <b>Тарифы мини-приложения</b>\n\n" + "\n".join(lines) + "\n\nВыберите тариф:",
        kb.as_markup(),
    )


@router.callback_query(F.data.startswith("cus:ma:t:"))
async def cus_ma_tariff(callback: CallbackQuery):
    key = callback.data.split(":")[3]
    t = await get_miniapp_tariff(key)
    if not t:
        await callback.answer("❌ Тариф не найден", show_alert=True)
        return
    await callback.answer()
    await _render(callback.message, _ma_card_text(t), _ma_card_kb(t))


MA_FIELDS = {
    "price": ("monthly_price", "цену за месяц в рублях", "price"),
    "base": ("base_gb", "базовый трафик в ГБ (∞ — безлимит)", "base"),
    "lte": ("lte_gb", "Выделенный канал в ГБ (0 — без канала)", "lte"),
    "devices": ("devices", "лимит устройств", "int"),
    "servers": ("servers", "количество серверов", "int"),
    "device_price": ("device_price", "доплату за устройство, ₽/мес", "price"),
}


@router.callback_query(F.data.startswith("cus:ma:edit:"))
async def cus_ma_edit(callback: CallbackQuery, state: FSMContext):
    _, _, _, key, field = callback.data.split(":")
    if field not in MA_FIELDS:
        await callback.answer("❌ Неизвестное поле", show_alert=True)
        return
    t = await get_miniapp_tariff(key)
    if not t:
        await callback.answer("❌ Тариф не найден", show_alert=True)
        return
    await state.set_state(CustomStates.ma_value)
    await state.update_data(ma_key=key, ma_field=field)
    await callback.answer()
    _, label, _ = MA_FIELDS[field]
    current = getattr(t, MA_FIELDS[field][0])
    await callback.message.answer(
        f"✏️ <b>{key}</b>: отправь {label}.\n"
        f"Сейчас: <b>{current}</b>" + CANCEL_HINT,
        reply_markup=back_kb("cus:ma"),
    )


@router.message(CustomStates.ma_value, F.text)
async def save_ma_value(message: Message, state: FSMContext):
    raw = message.text.strip().replace("₽", "").replace(" ", "")
    if raw == "-":
        await state.clear()
        await _after_cancel_input(message)
        return

    data = await state.get_data()
    key = data.get("ma_key")
    field = data.get("ma_field")
    column, _, kind = MA_FIELDS.get(field, (None, None, None))
    if not key or not column or not kind:
        await state.clear()
        await message.answer("⚠️ Что-то пошло не так, открой тариф заново.")
        return

    value = None
    if kind == "base":
        if raw in {"∞", "inf", "unlimited", "безлимит"}:
            value = None
        elif raw.isdigit():
            value = int(raw)
        else:
            await message.answer("⚠️ Нужно число ГБ или ∞ для безлимита. Попробуй ещё раз:")
            return
    elif kind == "lte":
        if raw in {"0", "нет", "none", "-"}:
            value = None
        elif raw.isdigit():
            value = int(raw)
        else:
            await message.answer("⚠️ Нужно число ГБ или 0 (без канала). Попробуй ещё раз:")
            return
    elif kind == "int":
        if not raw.isdigit():
            await message.answer("⚠️ Нужно целое число. Попробуй ещё раз:")
            return
        value = int(raw)
        if column == "devices":
            value = max(1, min(10, value))
        elif column == "servers":
            value = max(1, min(99, value))
    else:  # price
        if not raw.replace(".", "", 1).isdigit():
            await message.answer("⚠️ Нужна цена числом, например <code>199</code>. Попробуй ещё раз:")
            return
        value = max(0.0, float(raw))

    t = await update_miniapp_tariff(key, **{column: value})
    await state.clear()
    if not t:
        await message.answer("⚠️ Тариф не найден.")
        return
    await message.answer("✅ Сохранено.\n\n" + _ma_card_text(t), reply_markup=_ma_card_kb(t))


# ---- ПРОМОКОДЫ ----
PROMO_KINDS = {
    "unlimited": "Безлимитный трафик",
    "percent": "Скидка %",
    "fixed": "Скидка ₽",
}
PLAN_FILTERS: list[str | None] = [None, "1m", "3m", "6m", "12m"]


def _promo_card_text(p) -> str:
    kind = PROMO_KINDS.get(p.kind, p.kind)
    value = ""
    if p.kind == "percent":
        value = f" · {fmt_money(float(p.value))}%"
    elif p.kind == "fixed":
        value = f" · {fmt_money(float(p.value))} ₽"
    uses = "∞" if not p.max_uses else str(p.max_uses)
    expires = p.expires_at.strftime("%d.%m.%Y") if p.expires_at else "бессрочно"
    return (
        f"🎁 <b>{p.code}</b>\n\n"
        f"Тип: <b>{kind}{value}</b>\n"
        f"Использовано: <b>{p.used_count} / {uses}</b>\n"
        f"На пользователя: <b>{p.per_user_limit or '∞'}</b>\n"
        f"Тарифы: <b>{promo_plan_label(p.plan_keys)}</b>\n"
        f"Действует до: <b>{expires}</b>\n"
        f"Статус: <b>{'✅ активен' if p.is_active else '⏸ выключен'}</b>"
    )


def _promo_card_kb(p):
    kb = InlineKeyboardBuilder()
    kb.button(
        text=("⏸ Выключить" if p.is_active else "✅ Включить"),
        callback_data=f"cus:promo:toggle:{p.code}",
    )
    kb.button(text="🎯 Тарифы", callback_data=f"cus:promo:plan:{p.code}")
    kb.button(text="🗑 Удалить", callback_data=f"cus:promo:del:{p.code}")
    kb.button(text="⬅️ К списку", callback_data="cus:promos")
    kb.adjust(1)
    return kb.as_markup()


@router.callback_query(F.data == "cus:promos")
async def cus_promos(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    promos = await list_promos()
    if promos:
        lines = []
        for p in promos:
            uses = "∞" if not p.max_uses else str(p.max_uses)
            mark = "✅" if p.is_active else "⏸"
            lines.append(f"{mark} <b>{p.code}</b> — {PROMO_KINDS.get(p.kind, p.kind)} · {p.used_count}/{uses}")
        body = "\n".join(lines)
    else:
        body = "Пока нет промокодов."
    kb = InlineKeyboardBuilder()
    for p in promos:
        kb.button(text=f"{'✅' if p.is_active else '⏸'} {p.code}", callback_data=f"cus:promo:view:{p.code}")
    kb.button(text="➕ Создать промокод", callback_data="cus:promo:new")
    kb.button(text="⬅️ Назад", callback_data="cus:back")
    kb.adjust(1)
    await callback.answer()
    await _render(
        callback.message,
        f"🎁 <b>Промокоды</b>\n\n{body}\n\nВыберите промокод или создайте новый:",
        kb.as_markup(),
    )


@router.callback_query(F.data.startswith("cus:promo:view:"))
async def cus_promo_view(callback: CallbackQuery):
    code = normalize_promo(callback.data.split(":")[3])
    p = next((x for x in await list_promos(200) if x.code == code), None)
    if not p:
        await callback.answer("❌ Промокод не найден", show_alert=True)
        return
    await callback.answer()
    await _render(callback.message, _promo_card_text(p), _promo_card_kb(p))


@router.callback_query(F.data.startswith("cus:promo:toggle:"))
async def cus_promo_toggle(callback: CallbackQuery):
    code = normalize_promo(callback.data.split(":")[3])
    active = await toggle_promo(code)
    if active is None:
        await callback.answer("❌ Промокод не найден", show_alert=True)
        return
    await callback.answer("✅ Переключено")
    p = next((x for x in await list_promos(200) if x.code == code), None)
    if p:
        await _render(callback.message, _promo_card_text(p), _promo_card_kb(p))


@router.callback_query(F.data.startswith("cus:promo:del:"))
async def cus_promo_delete(callback: CallbackQuery, state: FSMContext):
    code = normalize_promo(callback.data.split(":")[3])
    await delete_promo(code)
    await cus_promos(callback, state)


@router.callback_query(F.data.startswith("cus:promo:plan:"))
async def cus_promo_plan(callback: CallbackQuery):
    code = normalize_promo(callback.data.split(":")[3])
    p = next((x for x in await list_promos(200) if x.code == code), None)
    if not p:
        await callback.answer("❌ Промокод не найден", show_alert=True)
        return
    try:
        idx = PLAN_FILTERS.index(p.plan_keys)
    except ValueError:
        idx = 0
    nxt = PLAN_FILTERS[(idx + 1) % len(PLAN_FILTERS)]
    await set_promo_plan_filter(code, nxt)
    p = next((x for x in await list_promos(200) if x.code == code), None)
    await callback.answer("✅ Тарифы обновлены")
    if p:
        await _render(callback.message, _promo_card_text(p), _promo_card_kb(p))


@router.callback_query(F.data == "cus:promo:new")
async def cus_promo_new(callback: CallbackQuery, state: FSMContext):
    await state.set_state(CustomStates.promo_code)
    await state.update_data(promo_kind=None, promo_value=0, promo_max=0, promo_days=0)
    await callback.answer()
    await callback.message.answer(
        "🎁 <b>Новый промокод</b>\n\n"
        "Отправь код (буквы/цифры, например <code>FIRST</code>)." + CANCEL_HINT,
        reply_markup=back_kb("cus:promos"),
    )


@router.message(CustomStates.promo_code, F.text)
async def save_promo_code(message: Message, state: FSMContext):
    raw = message.text.strip()
    if raw == "-":
        await state.clear()
        await _after_cancel_input(message)
        return
    code = normalize_promo(raw)
    if not code or len(code) > 32 or not all(c.isalnum() or c in "_-" for c in code):
        await message.answer("⚠️ Код: до 32 символов, буквы/цифры/_- . Попробуй ещё раз:")
        return
    if await get_promo(code):
        await message.answer("⚠️ Такой промокод уже есть. Отправь другой код:")
        return
    await state.update_data(promo_code=code)
    kb = InlineKeyboardBuilder()
    for kind, label in PROMO_KINDS.items():
        kb.button(text=label, callback_data=f"cus:promo:kind:{kind}")
    kb.button(text="⬅️ Отмена", callback_data="cus:promos")
    kb.adjust(1)
    await message.answer(
        f"🎁 Код <b>{code}</b>. Что он даёт?\n\n"
        "Для «первого месяца безлимита» выбери безлимит — код по умолчанию "
        "привяжется к тарифу 1 месяц.",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data.startswith("cus:promo:kind:"))
async def cus_promo_kind(callback: CallbackQuery, state: FSMContext):
    kind = callback.data.split(":")[3]
    if kind not in PROMO_KINDS:
        await callback.answer("❌", show_alert=True)
        return
    await state.update_data(promo_kind=kind)
    await callback.answer()
    if kind == "unlimited":
        await state.update_data(promo_value=0)
        await state.set_state(CustomStates.promo_max)
        await callback.message.answer(
            "♾ Безлимитный трафик.\n\nСколько всего использований? "
            "Отправь число (0 — без лимита):" + CANCEL_HINT,
            reply_markup=back_kb("cus:promos"),
        )
        return
    await state.set_state(CustomStates.promo_value)
    unit = "%" if kind == "percent" else "₽"
    await callback.message.answer(
        f"Отправь размер скидки в {unit}:" + CANCEL_HINT,
        reply_markup=back_kb("cus:promos"),
    )


@router.message(CustomStates.promo_value, F.text)
async def save_promo_value(message: Message, state: FSMContext):
    raw = message.text.strip().replace("%", "").replace("₽", "").replace(" ", "")
    if raw == "-":
        await state.clear()
        await _after_cancel_input(message)
        return
    if not raw.replace(".", "", 1).isdigit():
        await message.answer("⚠️ Нужно число. Попробуй ещё раз:")
        return
    await state.update_data(promo_value=float(raw))
    await state.set_state(CustomStates.promo_max)
    await message.answer(
        "Сколько всего использований? Отправь число (0 — без лимита):" + CANCEL_HINT,
        reply_markup=back_kb("cus:promos"),
    )


@router.message(CustomStates.promo_max, F.text)
async def save_promo_max(message: Message, state: FSMContext):
    raw = message.text.strip()
    if raw == "-":
        await state.clear()
        await _after_cancel_input(message)
        return
    if not raw.isdigit():
        await message.answer("⚠️ Нужно целое число (0 — без лимита). Попробуй ещё раз:")
        return
    await state.update_data(promo_max=int(raw))
    await state.set_state(CustomStates.promo_days)
    await message.answer(
        "Срок действия в днях (0 — бессрочно):" + CANCEL_HINT,
        reply_markup=back_kb("cus:promos"),
    )


@router.message(CustomStates.promo_days, F.text)
async def save_promo_days(message: Message, state: FSMContext):
    raw = message.text.strip()
    if raw == "-":
        await state.clear()
        await _after_cancel_input(message)
        return
    if not raw.isdigit():
        await message.answer("⚠️ Нужно целое число дней (0 — бессрочно). Попробуй ещё раз:")
        return
    data = await state.get_data()
    code = data.get("promo_code")
    kind = data.get("promo_kind", "unlimited")
    value = float(data.get("promo_value", 0))
    max_uses = int(data.get("promo_max", 0))
    days = int(raw)
    expires_at = _utcnow() + timedelta(days=days) if days > 0 else None

    p = await save_promo(
        code,
        kind=kind,
        value=value,
        # «Первый месяц безлимита» имеет смысл только на месячном тарифе;
        # админ может расширить список кнопкой «Тарифы».
        plan_keys="1m" if kind == "unlimited" else None,
        max_uses=max_uses,
        per_user_limit=1,
        expires_at=expires_at,
    )
    await state.clear()
    await message.answer(
        "✅ Промокод создан.\n\n" + _promo_card_text(p),
        reply_markup=_promo_card_kb(p),
    )


# ---- МАРКЕТИНГ ----
def _marketing_text(s: Settings) -> str:
    status = "Включены" if s.marketing_enabled else "Выключены"
    return (
        f"📨 <b>Маркетинговые сообщения</b>\n\n"
        f"Статус: <b>{status}</b>\n\n"
        f"Одноразовая скидка 20% на 1 месяц, действует 3 дня. Предложение отправляется через 3 дня "
        f"после пробной подписки, если покупок не было, или через 7 дней после платной подписки.\n\n"
        f"После включения отправка начинается через час, включая подходящих прежних пользователей. "
        f"Выключение останавливает новые сообщения; отправленные предложения действуют до срока.\n\n"
        f"<b>Предложение зарегистрировано:</b> 0\n"
        f"<b>Покупки со скидкой:</b> 0\n"
        f"<b>Срок предложения истёк:</b> 0\n"
        f"<b>Доставка не подтверждена:</b> 0\n"
        f"<b>Бот недоступен пользователю:</b> 0"
    )


@router.callback_query(F.data == "cus:marketing")
async def cus_marketing(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    s = await get_settings()
    await callback.answer()
    await _render(callback.message, _marketing_text(s), marketing_kb(s.marketing_enabled))


@router.callback_query(F.data == "cus:marketing:toggle")
async def cus_marketing_toggle(callback: CallbackQuery):
    async with SessionMaker() as session:
        s = await session.get(Settings, 1)
        s.marketing_enabled = not s.marketing_enabled
        await session.commit()
        enabled = s.marketing_enabled
    await callback.answer("✅ Включены" if enabled else "❌ Выключены", show_alert=True)
    await _render(callback.message, _marketing_text(await get_settings()), marketing_kb(enabled))


# ---- ПРОБНАЯ ПОДПИСКА ----
def _trial_text(s: Settings) -> str:
    status = "Включена" if s.trial_enabled else "Выключена"
    return (
        f"🎁 <b>Пробная подписка</b>\n\n"
        f"Цена: <b>Бесплатно</b>\n"
        f"Статус: <b>{status}</b>\n"
        f"Срок: <b>{s.trial_days} дн.</b>\n\n"
        f"Выберите срок новых пробных подписок:"
    )


@router.callback_query(F.data == "cus:trial")
async def cus_trial(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    s = await get_settings()
    await callback.answer()
    await _render(callback.message, _trial_text(s), trial_kb(s.trial_enabled, s.trial_days))


@router.callback_query(F.data == "cus:trial:toggle")
async def cus_trial_toggle(callback: CallbackQuery):
    async with SessionMaker() as session:
        s = await session.get(Settings, 1)
        s.trial_enabled = not s.trial_enabled
        await session.commit()
        enabled, days = s.trial_enabled, s.trial_days
    await callback.answer("✅ Включена" if enabled else "❌ Выключена", show_alert=True)
    await _render(callback.message, _trial_text(await get_settings()), trial_kb(enabled, days))


@router.callback_query(F.data.startswith("cus:trial:days:"))
async def cus_trial_days(callback: CallbackQuery):
    days = int(callback.data.split(":")[3])
    async with SessionMaker() as session:
        s = await session.get(Settings, 1)
        s.trial_days = days
        await session.commit()
    await callback.answer(f"✅ Срок: {days} дн.", show_alert=True)
    await _render(callback.message, _trial_text(await get_settings()), trial_kb(True, days))


# ---- КАНАЛ / ПОДДЕРЖКА / УВЕДОМЛЕНИЯ ----
@router.callback_query(F.data == "cus:channel")
async def cus_channel(callback: CallbackQuery, state: FSMContext):
    s = await get_settings()
    await state.set_state(CustomStates.channel)
    await callback.answer()
    await callback.message.answer(
        f"📢 <b>Канал новостей</b>\n"
        f"Текущая настройка: <b>{s.channel_url or '—'}</b>\n\n"
        f"Отправьте ID канала, публичную или приватную ссылку, либо перешлите сообщение из канала. "
        f"Для удаления отправьте <code>-</code>.\n\n"
        f"<i>Не забудьте добавить вашего бота в админы канала!</i>" + CANCEL_HINT,
        reply_markup=back_kb("cus:back"),
    )


@router.message(CustomStates.channel, F.text)
async def save_channel_text(message: Message, state: FSMContext):
    val = message.text.strip()
    if val == "-":
        val = ""
    elif message.forward_from_chat:
        val = str(message.forward_from_chat.id)
    async with SessionMaker() as session:
        s = await session.get(Settings, 1)
        s.channel_url = val[:256]
        await session.commit()
    await state.clear()
    await _delete_and_confirm(message, f"📢 Канал: <b>{val or '— (удалён)'}</b>")


@router.message(CustomStates.channel, F.forward_from_chat)
async def save_channel_fwd(message: Message, state: FSMContext):
    chat_id = str(message.forward_from_chat.id)
    async with SessionMaker() as session:
        s = await session.get(Settings, 1)
        s.channel_url = chat_id
        await session.commit()
    await state.clear()
    await _delete_and_confirm(message, f"📢 Канал: <b>{chat_id}</b>")


@router.callback_query(F.data == "cus:support")
async def cus_support(callback: CallbackQuery, state: FSMContext):
    s = await get_settings()
    await state.set_state(CustomStates.support)
    await callback.answer()
    await callback.message.answer(
        f"👨‍💻 <b>Техподдержка</b>\n"
        f"Текущая настройка: <b>{s.support_url or '—'}</b>\n\n"
        f"Отправьте ссылку на поддержку. Для удаления отправьте <code>-</code>." + CANCEL_HINT,
        reply_markup=back_kb("cus:back"),
    )


@router.message(CustomStates.support, F.text)
async def save_support(message: Message, state: FSMContext):
    val = message.text.strip()
    if val == "-":
        val = ""
    async with SessionMaker() as session:
        s = await session.get(Settings, 1)
        s.support_url = val[:256]
        await session.commit()
    await state.clear()
    await _delete_and_confirm(message, f"👨‍💻 Поддержка: <b>{val or '— (удалена)'}</b>")


@router.callback_query(F.data == "cus:logs")
async def cus_logs(callback: CallbackQuery, state: FSMContext):
    s = await get_settings()
    await state.set_state(CustomStates.logs)
    await callback.answer()
    current = f"ID {s.logs_channel}" if s.logs_channel else "Личные сообщения бота"
    await callback.message.answer(
        f"🔔 <b>Канал уведомлений</b>\n"
        f"Текущая настройка: <b>{current}</b>\n\n"
        f"Отправьте ID канала/группы (например: <code>-100123456789</code>).\n"
        f"Бот должен быть администратором канала с правом публикации сообщений.\n"
        f"Или отправьте <code>0</code>, чтобы получать уведомления в личные сообщения этого бота.\n"
        f"Для удаления отправьте <code>-</code>." + CANCEL_HINT,
        reply_markup=logs_kb(s),
    )


@router.message(CustomStates.logs, F.text)
async def save_logs(message: Message, state: FSMContext):
    raw = message.text.strip()
    if raw == "-":
        val = ""
    elif raw == "0":
        val = ""  # 0 = ЛС
    else:
        val = raw
    async with SessionMaker() as session:
        s = await session.get(Settings, 1)
        s.logs_channel = val[:64]
        await session.commit()
    await state.clear()
    current = f"ID {val}" if val else "Личные сообщения"
    await _delete_and_confirm(message, f"🔔 Уведомления: <b>{current}</b>")


# ---- САЙТ / ЭМОДЗИ ----
async def _sync_mini_app_button(s) -> None:
    """Кнопка Mini App у поля ввода: есть в гибриде, нет в автономном режиме."""
    try:
        from aiogram.types import MenuButtonDefault, MenuButtonWebApp, WebAppInfo
        from bot import all_bots
        show_mini_app = bool(settings.miniapp_url) and not is_autonomous(s)
        for target_bot in all_bots:
            if show_mini_app:
                await target_bot.set_chat_menu_button(
                    menu_button=MenuButtonWebApp(
                        text="Приложение",
                        web_app=WebAppInfo(url=settings.miniapp_url),
                    )
                )
            else:
                await target_bot.set_chat_menu_button(menu_button=MenuButtonDefault())
    except Exception:
        pass


@router.callback_query(F.data == "cus:site")
async def cus_site(callback: CallbackQuery):
    await callback.answer()
    s = await get_settings()
    autonomous = is_autonomous(s)
    status = "✅ включён" if getattr(s, "site_enabled", True) else "❌ выключен"
    if autonomous:
        app_status = "❌ отключено (автономный режим)"
    else:
        app_status = "✅ включено" if settings.miniapp_url else "❌ не настроено"
    if autonomous:
        explanation = (
            "Сейчас включён <b>автономный режим</b>: ни сайта, ни мини-приложения "
            "нет — всё управление и покупки идут через бота.\n"
            "Чтобы вернуть сайт и приложение, выберите «Гибрид» в "
            "🧭 Режиме работы бота."
        )
    else:
        explanation = (
            "Этот переключатель управляет только веб-сайтом. Если выключить, "
            "клиенты не увидят ни одной ссылки и упоминания сайта, но "
            "мини-приложение продолжит работать и останется главным меню бота.\n"
            "Меню и покупки в боте при этом не пропадают.\n\n"
            "Полностью отключить сайт вместе с мини-приложением можно отдельно: "
            "🧭 Режим работы бота → Автономный."
        )
    await _render(
        callback.message,
        (
            "🌐 <b>Отображение веб-сайта</b>\n\n"
            f"Веб-сайт: <b>{status}</b>\n"
            f"Мини-приложение: <b>{app_status}</b>\n\n"
            f"{explanation}\n\n"
            "Уведомления и покупки продолжают работать."
        ),
        site_mode_kb(s),
    )


@router.callback_query(F.data == "cus:site:toggle")
async def cus_site_toggle(callback: CallbackQuery):
    async with SessionMaker() as session:
        s = await session.get(Settings, 1)
        s.site_enabled = not bool(getattr(s, "site_enabled", True))
        await session.commit()
        enabled = s.site_enabled
    await callback.answer("✅ Сайт включён" if enabled else "❌ Сайт скрыт от клиентов")
    s = await get_settings()
    status = "✅ включён" if enabled else "❌ выключен"
    await _render(
        callback.message,
        f"🌐 <b>Отображение веб-сайта</b>\n\nСейчас: <b>{status}</b>",
        site_mode_kb(s),
    )
    # Кнопку Mini App у поля ввода обновляем независимо от видимости сайта,
    # но в автономном режиме мини-приложения нет.
    await _sync_mini_app_button(s)


@router.callback_query(F.data == "cus:emoji")
async def cus_emoji(callback: CallbackQuery):
    await callback.answer()
    s = await get_settings()
    import emoji as emoji_module
    enabled, count, name = emoji_module.status()
    lines = ["😀 <b>Кастомные эмодзи</b>", ""]
    if enabled and count:
        lines.append(f"Статус: <b>✅ включены</b> · {count} эмодзи")
        if name:
            lines.append(f"Пак: <b>{name}</b>")
    elif count:
        lines.append("Статус: <b>❌ выключены</b> (пак загружен)")
    else:
        lines.append("Статус: <b>❌ выключены</b>")
    lines += [
        "",
        "Отправьте ссылку вида <code>https://t.me/addemoji/ИмяПака</code>. "
        "Бот прочитает пак и автоматически заменит эмодзи в сообщениях.",
        "",
        "Включать пак может только владелец с Telegram Premium.",
    ]
    await _render(callback.message, "\n".join(lines), emoji_kb(s))


@router.callback_query(F.data == "cus:emoji:toggle")
async def cus_emoji_toggle(callback: CallbackQuery, state: FSMContext):
    import emoji as emoji_module
    enabled, count, _ = emoji_module.status()
    if not enabled:
        if not getattr(callback.from_user, "is_premium", False):
            await callback.answer(
                "Кастомные эмодзи доступны только с Telegram Premium",
                show_alert=True,
            )
            return
        if not count:
            await callback.answer(
                "Сначала укажите ссылку на пак эмодзи",
                show_alert=True,
            )
            return
    async with SessionMaker() as session:
        s = await session.get(Settings, 1)
        s.emoji_enabled = not bool(s.emoji_enabled)
        await session.commit()
        new_state = s.emoji_enabled
    await emoji_module.load_from_db()
    await callback.answer("✅ Эмодзи включены" if new_state else "❌ Эмодзи выключены")
    await cus_emoji(callback)


@router.callback_query(F.data == "cus:emoji:link")
async def cus_emoji_link(callback: CallbackQuery, state: FSMContext):
    await _prompt(
        callback,
        state,
        CustomStates.emoji_link,
        "🔗 Отправьте ссылку на пак кастомных эмодзи:\n\n"
        "<code>https://t.me/addemoji/MyPack</code>",
    )


async def _save_emoji_pack(bot: Bot, raw: str) -> tuple[bool, str]:
    import emoji as emoji_module
    name = emoji_module.parse_pack_name(raw)
    if not name:
        return False, "Не похоже на ссылку на пак. Пример: https://t.me/addemoji/MyPack"
    try:
        mapping = await emoji_module.fetch_pack(bot, name)
    except Exception as exc:  # noqa: BLE001
        return False, f"Не удалось прочитать пак: {exc}"
    if not mapping:
        return False, "В паке не найдено кастомных эмодзи."
    async with SessionMaker() as session:
        s = await session.get(Settings, 1)
        s.emoji_pack_url = raw.strip()[:256]
        s.emoji_pack_name = name[:128]
        s.emoji_map = __import__("json").dumps(mapping, ensure_ascii=False)
        await session.commit()
    await emoji_module.load_from_db()
    return True, f"Пак <b>{name}</b> сохранён: {len(mapping)} эмодзи."


@router.message(CustomStates.emoji_link, F.text)
async def save_emoji_link(message: Message, state: FSMContext):
    raw = message.text.strip()
    if raw == "-":
        await state.clear()
        return await _after_cancel_input(message)
    ok, result = await _save_emoji_pack(message.bot, raw)
    if not ok:
        await message.answer(f"⚠️ {result}" + CANCEL_HINT)
        return
    await state.clear()
    enabled = False
    if getattr(message.from_user, "is_premium", False):
        async with SessionMaker() as session:
            s = await session.get(Settings, 1)
            s.emoji_enabled = True
            enabled = True
            await session.commit()
        import emoji as emoji_module
        await emoji_module.load_from_db()
    tail = (
        "Эмодзи включены."
        if enabled
        else "Включить можно кнопкой ниже — для этого нужен Telegram Premium."
    )
    await _delete_and_confirm(message, f"✅ {result}\n\n{tail}")


@router.callback_query(F.data == "cus:emoji:refresh")
async def cus_emoji_refresh(callback: CallbackQuery):
    s = await get_settings()
    if not s.emoji_pack_url:
        await callback.answer("Пак не задан", show_alert=True)
        return
    ok, result = await _save_emoji_pack(callback.bot, s.emoji_pack_url)
    await callback.answer("Обновлено" if ok else "Ошибка", show_alert=True)
    if ok:
        await cus_emoji(callback)


@router.callback_query(F.data == "cus:emoji:clear")
async def cus_emoji_clear(callback: CallbackQuery):
    import emoji as emoji_module
    async with SessionMaker() as session:
        s = await session.get(Settings, 1)
        s.emoji_enabled = False
        s.emoji_pack_url = ""
        s.emoji_pack_name = ""
        s.emoji_map = None
        await session.commit()
    emoji_module.clear_mapping()
    await callback.answer("🗑 Пак забыт")
    await cus_emoji(callback)


@router.callback_query(F.data == "cus:logs:test")
async def cus_logs_test(callback: CallbackQuery):
    from notifications import send_admin
    ok = await send_admin(
        callback.bot,
        "🏓 <b>Тестовое уведомление</b>\n\nКанал логов настроен корректно.",
        kind="test",
    )
    await callback.answer(
        "✅ Отправлено" if ok else "⚠️ Не удалось отправить",
        show_alert=True,
    )


# ---- ЧАСОВОЙ ПОЯС ----
@router.callback_query(F.data == "cus:tz")
async def cus_tz(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    s = await get_settings()
    await callback.answer()
    await _render(
        callback.message,
        f"🕓 <b>Текущий часовой пояс: {s.timezone_offset}</b>\n\nВыберите ваш часовой пояс:",
        tz_kb(s.timezone_offset),
    )


@router.callback_query(F.data.startswith("cus:tz:"))
async def cus_tz_set(callback: CallbackQuery):
    h = int(callback.data.split(":")[2])
    label = f"UTC{h:+03d}:00"
    async with SessionMaker() as session:
        s = await session.get(Settings, 1)
        s.timezone_offset = label
        await session.commit()
    await callback.answer(f"✅ {label}", show_alert=True)
    await _render(
        callback.message,
        f"🕓 <b>Текущий часовой пояс: {label}</b>\n\nВыберите ваш часовой пояс:",
        tz_kb(label),
    )


# ---- ТУМБЛЕРЫ ----
@router.callback_query(F.data.startswith("cus:tgl:"))
async def cus_toggle(callback: CallbackQuery):
    field = callback.data.split(":")[2]
    allowed = {"roulette_enabled", "gifts_enabled", "own_vpn_enabled"}
    if field not in allowed:
        await callback.answer("⛔ Недоступно", show_alert=True)
        return
    async with SessionMaker() as session:
        s = await session.get(Settings, 1)
        setattr(s, field, not getattr(s, field))
        await session.commit()
    await callback.answer("✅ Переключено")
    await _render_custom(callback.message)


# ---- хелперы ----
async def _after_cancel_input(message: Message):
    """После '-' в FSM — показываем кастомизацию заново."""
    try:
        await message.delete()
    except Exception:
        pass
    await message.answer("✅ Отменено.")
    s = await get_settings()
    plans = await get_plans()
    prices_lines = "\n".join(f"• {p.name} — {fmt_money(float(p.price))}₽" for p in plans)
    trial = f"включена, {s.trial_days} дн." if s.trial_enabled else "выключена"
    await message.answer(
        f"⚙️ <b>Кастомизация (конфиг)</b>\n\n"
        f"✏️ Название: <b>{s.bot_name}</b>\n"
        f"💰 Базовые цены:\n{prices_lines}\n"
        f"🎁 Пробная подписка: <b>{trial}</b>",
        reply_markup=custom_menu_kb(s),
    )


async def _delete_and_confirm(message: Message, text: str):
    try:
        await message.delete()
    except Exception:
        pass
    await message.answer(text)


# ========= РАССЫЛКА =========
@router.callback_query(F.data == "adm:broadcast")
async def bc_start(callback: CallbackQuery, state: FSMContext):
    await state.set_state(BroadcastStates.waiting)
    await callback.answer()
    await callback.message.answer(
        "📢 Отправь сообщение для рассылки — текст, фото, видео, что угодно." + CANCEL_HINT,
        reply_markup=back_kb("adm:main"),
    )


@router.message(BroadcastStates.waiting, F.text == "-")
async def bc_cancel_input(message: Message, state: FSMContext):
    await state.clear()
    try:
        await message.delete()
    except Exception:
        pass
    await message.answer("✅ Отменено.", reply_markup=admin_main_kb())


@router.message(BroadcastStates.waiting)
async def bc_preview(message: Message, state: FSMContext):
    await state.update_data(chat_id=message.chat.id, message_id=message.message_id)
    await state.set_state(BroadcastStates.confirm)
    await message.answer(
        f"👀 <b>Превью выше</b> ☝️\n\nПолучателей: <b>{await _users_count()}</b>\nОтправляем?",
        reply_markup=confirm_kb(),
    )


@router.message(BroadcastStates.confirm)
async def bc_extra(message: Message):
    await message.answer("⚠️ Сначала подтверди или отмени рассылку кнопками выше.")


@router.callback_query(F.data == "bc:cancel")
async def bc_cancel(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    await state.clear()
    await callback.answer("❌ Отменено")
    if data.get("chat_id") and data.get("message_id"):
        try:
            await callback.bot.delete_message(chat_id=data["chat_id"], message_id=data["message_id"])
        except Exception:
            pass
    await callback.message.delete()
    await callback.message.answer("Рассылка отменена.", reply_markup=admin_main_kb())


@router.callback_query(BroadcastStates.confirm, F.data == "bc:send")
async def bc_send(callback: CallbackQuery, state: FSMContext, bot: Bot):
    data = await state.get_data()
    await state.clear()
    await callback.answer()

    status = await callback.message.edit_text("⏳ Рассылка идёт...")
    ok = failed = 0

    async with SessionMaker() as session:
        user_ids = (await session.scalars(
            select(User.id).where(User.is_banned == False)  # noqa: E712
        )).all()

    for uid in user_ids:
        try:
            await bot.copy_message(chat_id=uid, from_chat_id=data["chat_id"], message_id=data["message_id"])
            ok += 1
        except Exception:
            failed += 1
        await asyncio.sleep(0.05)

    try:
        await bot.delete_message(chat_id=data["chat_id"], message_id=data["message_id"])
    except Exception:
        pass
    await status.delete()

    await callback.message.answer(
        f"📢 <b>Рассылка завершена</b>\n\n✅ Доставлено: <b>{ok}</b>\n❌ Не доставлено: <b>{failed}</b>",
        reply_markup=admin_main_kb(),
    )


async def _users_count() -> int:
    async with SessionMaker() as session:
        return await session.scalar(
            select(func.count()).select_from(User).where(User.is_banned == False)  # noqa: E712
        ) or 0


# ========= /cancel (оставил как запасной путь) =========
@router.message(F.text == "/cancel")
async def cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("✅ Отменено.", reply_markup=admin_main_kb())