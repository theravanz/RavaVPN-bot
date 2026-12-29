import re

import aiohttp
from aiogram import Router, F
from aiogram.filters import CommandStart, CommandObject, Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message, WebAppInfo
from aiogram.utils.keyboard import InlineKeyboardBuilder

from config import settings
from database import (
    SessionMaker, User,
    MAX_TRANSACTION_RUB,
    PaymentUnavailable,
    attach_referral, ensure_referral_code, find_user_by_ref_code,
    get_miniapp_tariff, get_miniapp_tariffs,
    get_plan, get_settings, get_user, reserve_promo,
    set_promo_redemption, upsert_user, validate_promo,
)
from payments.service import active_providers, provider_methods
from keyboards import main_menu_keyboard
from legal_docs import DOC_BUTTONS, get_doc
from pricing import (
    MONTHS,
    custom_monthly,
    custom_range,
    lte_label,
    lte_steps,
    months_key,
    months_label,
    price_breakdown,
    traffic_label,
    traffic_steps,
)
from texts import get_brand, get_main_menu_text, get_stub_text
from web_client import fetch_web_stats, web_post
from notifications import (
    build_purchase_text,
    miniapp_url,
    plan_context,
    send_admin,
    site_visible,
    subscription_kb,
    build_payment_admin,
)
from workers import log_new_user

router = Router()

AUTH_CODE_RE = re.compile(r"^[0-9a-f]{48}$")  # randomBytes(24) от сайта


async def _swap(callback: CallbackQuery, text: str, kb=None):
    """Заменить сообщение, с которым взаимодействовали: правим на месте,
    если не вышло (фото и т.п.) — удаляем старое и шлём новое."""
    m = callback.message
    if m and m.from_user and m.from_user.is_bot:
        try:
            await m.edit_text(text, reply_markup=kb)
            return
        except Exception:
            pass
    if m:
        try:
            await m.delete()
        except Exception:
            pass
    await callback.message.answer(text, reply_markup=kb)


def _back_to_menu_kb():
    kb = InlineKeyboardBuilder()
    kb.button(text="↩️ Главное меню", callback_data="menu:back")
    kb.adjust(1)
    return kb.as_markup()


async def _assistant_guard(callback: CallbackQuery) -> bool:
    """В режиме «помощник» эти разделы доступны только в основном интерфейсе."""
    s = await get_settings()
    if getattr(s, "bot_mode", "hybrid") != "assistant":
        return False
    show_site = site_visible(s)
    app = miniapp_url(s)
    if not show_site and not app:
        return False
    kb = InlineKeyboardBuilder()
    if show_site:
        from keyboards import _site_url
        kb.button(text="🌐 Открыть на сайте", url=_site_url(s))
        hint = (
            "🌐 Бот сейчас работает <b>как помощник сайта</b>: здесь только вход по коду.\n"
            "Этот раздел доступен в личном кабинете на сайте 👇"
        )
    else:
        kb.button(text="🚀 Открыть приложение", web_app=WebAppInfo(url=app))
        hint = (
            "🚀 Этот раздел доступен в <b>мини-приложении</b>.\n"
            "Откройте его кнопкой ниже 👇"
        )
    kb.adjust(1)
    await callback.message.answer(text=hint, reply_markup=kb.as_markup())
    return True


TG_SUPPORT_URL = "https://t.me/ravaconnecthelp"
TG_SUPPORT_LABEL = "Написать в поддержку"

METHOD_LABELS = {
    "sbp": "СБП",
    "card": "Карта",
    "crypto": "Крипта",
    "intl_card": "Карта (Intl)",
}


def _method_label(method: str) -> str:
    return METHOD_LABELS.get(method, method)


def _payment_kb(active: list[str], gateway: str | None, method: str | None):
    """Клавиатура шага оплаты: выбор шлюза (если их два) и способа."""
    kb = InlineKeyboardBuilder()
    if len(active) > 1:
        for gid in active:
            title = gid.capitalize()
            kb.button(
                text=("✅ " if gid == gateway else "") + f"🏦 {title}",
                callback_data=f"buy:gw:{gid}",
            )
    if gateway:
        for m in provider_methods(gateway):
            kb.button(
                text=("✅ " if m == method else "") + _method_label(m),
                callback_data=f"buy:pay:{m}",
            )
        kb.button(text="✅ Оплатить", callback_data="buy:checkout")
    kb.adjust(1)
    return kb.as_markup()

SECTION_NAMES = {
    "subscribe": "Подписка",
    "referral": "Реферальная программа",
    "roulette": "Рулетка",
    "promo": "Промокод",
    "info": "INFO",
    "own_vpn": "Хочу свой VPN",
    "lang": "Change language",
}


async def send_main_menu(message: Message):
    s = await get_settings()
    kb = main_menu_keyboard(s)

    if s.main_menu_photo_id:
        try:
            await message.answer_photo(
                photo=s.main_menu_photo_id,
                caption=get_main_menu_text(s, message.bot),
                reply_markup=kb,
            )
            return
        except Exception:
            pass

    await message.answer(text=get_main_menu_text(s, message.bot), reply_markup=kb)


@router.message(CommandStart())
async def cmd_start(message: Message, command: CommandObject = None):
    args = command.args if command else None
    s = await get_settings()
    if args and AUTH_CODE_RE.match(args) and site_visible(s):
        # payload — код авторизации на сайте (24 hex)
        kb = InlineKeyboardBuilder()
        kb.button(text="✅ Да, войти", callback_data=f"auth:yes:{args}")
        kb.button(text="❌ Нет, отменить", callback_data=f"auth:no:{args}")
        kb.adjust(2)

        await message.answer(
            text=f"🔐 <b>Подтвердите авторизацию на сайте</b>\n\nКод входа: <code>{args[:8]}...</code>\n\nВы запрашивали вход в {get_brand(message.bot, s)[0]}?",
            reply_markup=kb.as_markup(),
        )
        return

    created = await upsert_user(
        message.from_user.id, message.from_user.username, message.bot.id
    )
    if created:
        await log_new_user(
            message.bot,
            message.from_user.id,
            message.from_user.username,
        )

    if args and args.startswith("gift_"):
        gift_code = args[5:]
        if not re.fullmatch(r"[0-9a-f-]{36}", gift_code, re.IGNORECASE):
            await message.answer("⚠️ Ссылка на подарок недействительна.")
            return
        app = miniapp_url(s)
        if not app:
            await message.answer("Откройте мини-приложение, чтобы забрать подарок.")
            return
        kb = InlineKeyboardBuilder()
        kb.button(
            text="🎁 Забрать подарок",
            web_app=WebAppInfo(url=f"{app.rstrip('/')}/gift?code={gift_code}"),
        )
        kb.adjust(1)
        await message.answer(
            "🎁 Вам подарили подписку! Нажмите кнопку, чтобы активировать её на этом аккаунте.",
            reply_markup=kb.as_markup(),
        )
        return

    if args and args.startswith("ref_"):
        await handle_referral_start(message, args)

    await send_main_menu(message)


async def handle_referral_start(message: Message, ref_code: str):
    """Друг пришёл по реферальной ссылке: локально привязываем + событие на сайт (outbox)."""
    tg_id = message.from_user.id
    username = message.from_user.username

    inviter = await find_user_by_ref_code(ref_code)
    if not inviter:
        await message.answer("⚠️ Ссылка недействительна — пригласивший не найден.")
        return

    attached = await attach_referral(tg_id, username, inviter.id)
    if attached:
        await web_post(
            "referral_attach",
            "/api/referrals/event",
            {"tgId": str(tg_id), "tgUsername": username, "refCode": ref_code},
        )
        s = await get_settings()
        await message.answer(
            f"🎉 Вас пригласил <b>{('@' + inviter.username) if inviter.username else 'друг'}</b>! "
            f"Приятного пользования {get_brand(message.bot, s)[0]}."
        )
    # повторный переход по чужой ссылке — просто игнорируем (уже приглашён)


@router.callback_query(F.data == "menu:referral")
async def referral_menu(callback: CallbackQuery):
    """Реферальная программа: код и баланс из локального кэша, статистика — best-effort с сайта."""
    await callback.answer()
    if await _assistant_guard(callback):
        return
    tg_id = callback.from_user.id
    s = await get_settings()

    # Единый источник истины — сайт: берём его код, локальный только как запасной
    stats = await fetch_web_stats(tg_id)
    if stats:
        code = stats["refCode"]
        # сохраняем сайт-код в локальное зеркало, чтобы он же ушёл в пригласительные события
        await ensure_referral_code(tg_id, callback.from_user.username)
        async with SessionMaker() as session:
            u2 = await session.get(User, tg_id)
            if u2 and u2.referral_code != code:
                u2.referral_code = code
                await session.commit()
    else:
        code = await ensure_referral_code(tg_id, callback.from_user.username)

    bot_link = f"https://t.me/{get_brand(callback.bot, s)[1]}?start={code}"
    u = await get_user(tg_id)

    balance = float(u.referral_balance or 0) if u else 0.0
    invited_note = ""

    if stats:
        balance = stats["balance"] / 100
        invited_note = f"\n👥 Приглашено: <b>{stats['invited']}</b> · оплатили: <b>{stats['connected']}</b>"
    else:
        invited_note = "\n👥 Статистика приглашённых появится позже."

    await _swap(
        callback,
        text=(
            "👥 <b>Реферальная программа</b>\n\n"
            "Приглашайте друзей — вы получаете <b>40%</b> от каждого их платежа на партнёрский баланс.\n\n"
            f"🔗 Ваша ссылка:\n<code>{bot_link}</code>\n"
            f"{invited_note}\n"
            f"💰 Баланс: <b>{balance:,.2f} ₽</b>\n\n"
            "Балансом можно оплатить подписку или подарок — при покупке он применится автоматически."
        ),
        kb=_back_to_menu_kb(),
    )


# ========= ПОКУПКА ПОДПИСКИ: тарифы как в мини-приложении =========

class BuyFSM(StatesGroup):
    promo = State()          # ждём текст промокода
    email = State()          # ждём email для чека
    payment = State()        # выбранный способ оплаты запоминаем в data


def _rub(value) -> str:
    return f"{float(value):,.0f}".replace(",", " ")


def _step_label(step: dict) -> str:
    gb = step.get("gb")
    if gb is None:
        return "∞"
    if int(gb) >= 1024:
        return "1 ТБ"
    return f"{int(gb)} ГБ"


def _tariff_button(t) -> str:
    if t.key == "CUSTOM":
        low, high = custom_range(t)
        return f"CUSTOM — {_rub(low)}–{_rub(high)} ₽/мес"
    return f"{t.name} — {_rub(t.monthly_price)} ₽/мес · {t.devices} устр."


async def _kb_tariffs():
    """Тарифы те же, что в мини-приложении (таблица miniapp_tariffs)."""
    kb = InlineKeyboardBuilder()
    for t in await get_miniapp_tariffs(only_active=True):
        kb.button(text=_tariff_button(t), callback_data=f"buy:tier:{t.key}")
    kb.button(text="⬅️ Назад", callback_data="menu:main")
    kb.adjust(1)
    return kb.as_markup()


def _kb_back_to_tariffs():
    kb = InlineKeyboardBuilder()
    kb.button(text="⬅️ К тарифам", callback_data="menu:subscribe")
    kb.adjust(1)
    return kb.as_markup()


def _price_range(t) -> tuple[float, float]:
    if t.key == "CUSTOM":
        return custom_range(t)
    monthly = float(t.monthly_price or 0)
    return monthly, monthly


def _duration_kb(t, monthly: float):
    kb = InlineKeyboardBuilder()
    price_range = _price_range(t)
    for months in MONTHS:
        p = price_breakdown(monthly, t.key, months, price_range)
        label = f"{months_label(months)} — {_rub(p['total'])} ₽"
        if p["benefit"]:
            label += f" · выгода {_rub(p['benefit'])} ₽"
        callback = (
            f"buy:cust:go:{months}"
            if t.key == "CUSTOM"
            else f"buy:dur:{t.key}:{months}"
        )
        kb.button(text=label, callback_data=callback)
    kb.button(text="↩️ Другой тариф", callback_data="menu:subscribe")
    kb.adjust(1)
    return kb.as_markup()


def _custom_values(data: dict, t) -> tuple[int, int, int]:
    traffic = traffic_steps(t)
    lte = lte_steps(t)
    traffic_idx = min(max(0, int(data.get("traffic_idx", 0))), len(traffic) - 1)
    lte_idx = min(max(0, int(data.get("lte_idx", 0))), len(lte) - 1)
    devices = min(max(1, int(data.get("devices", 1))), max(1, int(t.devices or 1)))
    return traffic_idx, lte_idx, devices


def _custom_text(t, traffic_idx: int, lte_idx: int, devices: int) -> str:
    traffic = traffic_steps(t)[traffic_idx]
    lte = lte_steps(t)[lte_idx]
    monthly = custom_monthly(t, traffic_idx, lte_idx, devices)
    return (
        "💎 <b>Сборка CUSTOM</b>\n\n"
        f"📶 Трафик: <b>{_step_label(traffic)}</b>\n"
        f"📡 Выделенный канал: <b>{_step_label(lte)}</b>\n"
        f"💻 Устройств: <b>{devices}</b>\n\n"
        f"Итого: <b>{_rub(monthly)} ₽/мес</b>\n\n"
        "<i>Настройте параметры и выберите срок.</i>"
    )


def _custom_kb(t, traffic_idx: int, lte_idx: int, devices: int):
    traffic = traffic_steps(t)
    lte = lte_steps(t)
    next_traffic = (traffic_idx + 1) % len(traffic)
    next_lte = (lte_idx + 1) % len(lte)
    kb = InlineKeyboardBuilder()
    kb.button(
        text=f"📶 Трафик: {_step_label(traffic[traffic_idx])} ▸",
        callback_data=f"buy:cust:traffic:{next_traffic}",
    )
    kb.button(
        text=f"📡 Выделенный канал: {_step_label(lte[lte_idx])} ▸",
        callback_data=f"buy:cust:lte:{next_lte}",
    )
    kb.button(text="➖", callback_data=f"buy:cust:dev:{max(1, devices - 1)}")
    kb.button(text=f"💻 {devices} устр.", callback_data="noop")
    kb.button(
        text="➕",
        callback_data=f"buy:cust:dev:{min(max(1, int(t.devices or 1)), devices + 1)}",
    )
    kb.button(text="Дальше: срок →", callback_data="buy:cust:next")
    kb.button(text="↩️ Другой тариф", callback_data="menu:subscribe")
    kb.adjust(1, 1, 3, 1, 1)
    return kb.as_markup()


async def _edit_or_send(callback: CallbackQuery, text: str, kb=None):
    try:
        await callback.message.edit_text(text, reply_markup=kb)
    except Exception:
        await callback.message.answer(text, reply_markup=kb)


def _order_amount(data: dict, t, promo_obj=None) -> tuple[float, dict]:
    months = int(data.get("months", 1))
    monthly = float(data.get("monthly") or (t.monthly_price if t else 0))
    price_range = _price_range(t) if t is not None else None
    pricing = price_breakdown(monthly, t.key if t else "1m", months, price_range)
    amount = float(pricing["total"])
    if promo_obj is not None:
        if promo_obj.kind == "percent":
            amount = round(amount * (1 - min(100.0, float(promo_obj.value)) / 100), 2)
        elif promo_obj.kind == "fixed":
            amount = max(0.0, round(amount - float(promo_obj.value), 2))
    return amount, pricing


@router.callback_query(F.data == "noop")
async def noop_cb(callback: CallbackQuery):
    await callback.answer()


@router.callback_query(F.data == "menu:subscribe")
async def subscribe_menu(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    if await _assistant_guard(callback):
        return
    await state.clear()

    # Проверяем активную подписку
    from database import get_active_subscription
    from datetime import datetime

    sub = await get_active_subscription(callback.from_user.id)

    if sub:
        # Показываем управление существующей подпиской
        plan_name, monthly_price, _plan_id = await plan_context(
            callback.from_user.id, sub.plan
        )
        delta = sub.expires_at - datetime.utcnow()
        days_left = max(delta.days, 0)
        hours_left = delta.seconds // 3600 if delta.total_seconds() > 0 else 0

        # Берём название проекта из настроек
        s = await get_settings()
        project_name = get_brand(callback.bot, s)[0]
        app = miniapp_url(s)
        site = settings.web_app_url if site_visible(s) and settings.web_app_url else None
        connect_url = (
            f"{site.rstrip('/')}/connect?user={callback.from_user.id}"
            if site else None
        )
        price = monthly_price or 250

        text = (
            f"💳 <b>Подписка {project_name}</b>\n\n"
            f"ℹ️ Статус: 🟢 <b>Активна</b>\n"
            f"💎 Тариф: <b>{plan_name}</b>\n"
            f"🕓 Осталось: <b>{days_left} дн. {hours_left} ч.</b>\n"
            f"💻 Лимит устройств: <b>{sub.devices}</b>\n"
            f"📅 Действует до: <b>{sub.expires_at:%d.%m.%Y}</b>\n\n"
            f"⚠️ Продление — <b>{price:,.0f} ₽</b> в месяц. "
            "Если не продлить, подписка будет приостановлена."
        )
        if not app and not site:
            text += (
                "\n\n<i>Управление устройствами в боте пока в разработке — "
                "кнопка ниже сообщит об этом.</i>"
            )

        kb = InlineKeyboardBuilder()
        if app:
            kb.button(text="🚀 Открыть приложение", web_app=WebAppInfo(url=app))
            kb.button(text="🛠 Управление устройствами", web_app=WebAppInfo(url=f"{app}/devices"))
        elif connect_url:
            kb.button(text="🔗 Подключиться", url=connect_url)
        if connect_url:
            kb.button(text="📋 Скопировать ссылку", callback_data=f"copy:connect:{callback.from_user.id}")
        kb.button(text="🎁 Подарить подписку", callback_data="menu:gifts")
        if not app:
            kb.button(text="🛠 Управление устройствами", callback_data="menu:devices")
        kb.button(text="🔁 Продлить", callback_data="menu:renew")
        kb.button(text="🔄 Автопродление", callback_data="menu:autorenew")
        kb.button(text="⬅️ Назад", callback_data="menu:main")
        kb.adjust(1)

        await _swap(callback, text=text, kb=kb.as_markup())
        return

    # Нет активной подписки — показываем покупку
    await _swap(
        callback,
        text=(
            "💎 <b>Оформление подписки</b>\n\n"
            "Тарифы и цены — как в приложении. Подписка — от одного месяца, "
            "чем дольше срок, тем выгоднее.\n\n"
            "<b>Шаг 1 из 3</b> — выберите тариф:"
        ),
        kb=await _kb_tariffs(),
    )


@router.callback_query(F.data == "menu:renew")
async def renew_menu(callback: CallbackQuery, state: FSMContext):
    """Продление: показываем те же тарифы, что и в мини-приложении."""
    await callback.answer()
    if await _assistant_guard(callback):
        return
    await state.clear()
    await _swap(
        callback,
        text=(
            "🔁 <b>Продление подписки</b>\n\n"
            "Выберите тариф — новый срок прибавится к текущей подписке.\n\n"
            "<b>Шаг 1 из 3</b> — выберите тариф:"
        ),
        kb=await _kb_tariffs(),
    )


@router.callback_query(F.data.startswith("buy:tier:"))
async def buy_tier(callback: CallbackQuery, state: FSMContext):
    key = callback.data.split(":", 2)[2]
    t = await get_miniapp_tariff(key)
    if not t or not t.is_active:
        await callback.answer("Тариф недоступен", show_alert=True)
        return
    await callback.answer()

    await state.update_data(tier=key)
    if key == "CUSTOM":
        await state.update_data(traffic_idx=0, lte_idx=0, devices=1)
        traffic_idx, lte_idx, devices = _custom_values(await state.get_data(), t)
        await _edit_or_send(
            callback,
            _custom_text(t, traffic_idx, lte_idx, devices),
            _custom_kb(t, traffic_idx, lte_idx, devices),
        )
        return

    monthly = float(t.monthly_price or 0)
    traffic = traffic_label(t.base_gb)
    lte = f" · Выделенный канал {t.lte_gb} ГБ" if t.lte_gb else ""
    text = (
        f"💎 <b>{t.name}</b> — {_rub(monthly)} ₽/мес\n\n"
        f"📶 Трафик: {traffic}{lte}\n"
        f"💻 Устройств: {t.devices}\n"
        f"🌍 Серверов: {t.servers}\n\n"
        "<b>Шаг 2 из 3</b> — выберите срок:"
    )
    await _edit_or_send(callback, text, _duration_kb(t, monthly))


@router.callback_query(F.data.startswith("buy:cust:"))
async def buy_custom(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    parts = callback.data.split(":")
    action = parts[2]
    data = await state.get_data()
    t = await get_miniapp_tariff(data.get("tier", ""))
    if not t:
        await _edit_or_send(
            callback,
            "⚠️ Тариф не найден. Начните заново.",
            _kb_back_to_tariffs(),
        )
        return

    traffic_idx, lte_idx, devices = _custom_values(data, t)

    if action == "traffic":
        traffic_idx = int(parts[3])
    elif action == "lte":
        lte_idx = int(parts[3])
    elif action == "dev":
        devices = int(parts[3])
    elif action == "next":
        traffic = traffic_steps(t)[traffic_idx]
        lte = lte_steps(t)[lte_idx]
        monthly = custom_monthly(t, traffic_idx, lte_idx, devices)
        await state.update_data(
            traffic_idx=traffic_idx,
            lte_idx=lte_idx,
            devices=devices,
            monthly=monthly,
            traffic_gb=traffic["gb"],
            lte_gb=lte["gb"],
        )
        text = (
            f"💎 <b>CUSTOM</b> — {_rub(monthly)} ₽/мес\n\n"
            f"📶 {_step_label(traffic)} · 📡 Выделенный канал {_step_label(lte)} · 💻 {devices} устр.\n\n"
            "<b>Шаг 2 из 3</b> — выберите срок:"
        )
        await _edit_or_send(callback, text, _duration_kb(t, monthly))
        return
    elif action == "go":
        months = int(parts[3])
        await state.update_data(months=months)
        await _start_promo_step(callback, state)
        return

    traffic_idx, lte_idx, devices = _custom_values(
        {"traffic_idx": traffic_idx, "lte_idx": lte_idx, "devices": devices}, t
    )
    await state.update_data(
        traffic_idx=traffic_idx, lte_idx=lte_idx, devices=devices
    )
    await _edit_or_send(
        callback,
        _custom_text(t, traffic_idx, lte_idx, devices),
        _custom_kb(t, traffic_idx, lte_idx, devices),
    )


@router.callback_query(F.data.startswith("buy:dur:"))
async def buy_duration(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    _, _, key, months = callback.data.split(":")
    t = await get_miniapp_tariff(key)
    if not t:
        await _edit_or_send(
            callback,
            "⚠️ Тариф не найден. Начните заново.",
            _kb_back_to_tariffs(),
        )
        return

    months = int(months)
    await state.update_data(
        tier=key,
        months=months,
        devices=int(t.devices or 1),
        monthly=float(t.monthly_price or 0),
        traffic_gb=t.base_gb,
        lte_gb=t.lte_gb,
    )
    await _start_promo_step(callback, state)


async def _start_promo_step(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    t = await get_miniapp_tariff(data.get("tier", ""))
    months = int(data.get("months", 1))
    devices = int(data.get("devices", (t.devices if t else 1) or 1))
    await state.set_state(BuyFSM.promo)
    await state.update_data(promo=None)
    kb = InlineKeyboardBuilder()
    kb.button(text="Пропустить →", callback_data="buy:skip")
    kb.button(text="↩️ К тарифам", callback_data="menu:subscribe")
    kb.adjust(1)
    await _edit_or_send(
        callback,
        (
            "🎁 <b>Шаг 3 из 4</b> — промокод.\n\n"
            f"Тариф «{t.name if t else '—'}» · {months_label(months)} · {devices} устр.\n\n"
            "Если у вас есть промокод — отправьте его следующим сообщением. "
            "Нет — нажмите «Пропустить»."
        ),
        kb.as_markup(),
    )
    await state.update_data(step_msg=callback.message.message_id)


@router.message(BuyFSM.promo, F.text)
async def buy_promo_input(message: Message, state: FSMContext):
    promo = message.text.strip()
    data = await state.get_data()
    plan_key = months_key(data.get("months", 1))

    promo_obj, err = await validate_promo(promo, message.from_user.id, plan_key)
    if err:
        await message.answer(
            f"⚠️ {err}.\n\nОтправь другой промокод или нажми «Пропустить»."
        )
        return

    # подчищаем сообщение шага с промокодом
    try:
        await message.bot.delete_message(message.chat.id, data.get("step_msg"))
    except Exception:
        pass

    await state.update_data(promo=promo_obj.code)
    await _ask_email(message, state)


@router.callback_query(F.data == "buy:skip")
async def buy_promo_skipped(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await state.update_data(promo=None)
    await _ask_email(callback.message, state)


EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]{2,}$")


async def _ask_email(msg_for: Message, state: FSMContext):
    """Обязательный шаг: email для чека и идентификации платежа."""
    data = await state.get_data()
    t = await get_miniapp_tariff(data.get("tier", ""))
    months = int(data.get("months", 1))
    devices = int(data.get("devices", (t.devices if t else 1) or 1))

    await state.set_state(BuyFSM.email)
    kb = InlineKeyboardBuilder()
    kb.button(text="↩️ К тарифам", callback_data="menu:subscribe")
    kb.adjust(1)
    sent = await msg_for.answer(
        text=(
            "📧 <b>Шаг 4 из 4</b> — email для чека.\n\n"
            f"Тариф «{t.name if t else '—'}» · {months_label(months)} · {devices} устр.\n\n"
            "Укажите действующий адрес электронной почты — на него придёт чек, "
            "и по нему можно будет восстановить платёж.\n\n"
            "Отправьте email одним сообщением."
        ),
        reply_markup=kb.as_markup(),
    )
    await state.update_data(email_msg=sent.message_id)


@router.message(BuyFSM.email, F.text)
async def buy_email_input(message: Message, state: FSMContext):
    email = (message.text or "").strip()
    if not EMAIL_RE.match(email):
        await message.answer(
            "⚠️ Похоже, это не email. Отправьте адрес в формате <code>name@example.com</code>."
        )
        return

    data = await state.get_data()
    try:
        await message.bot.delete_message(message.chat.id, data.get("email_msg"))
    except Exception:
        pass

    await state.update_data(email=email)
    await _show_payment_step(message, state)


async def _show_payment_step(msg_for: Message, state: FSMContext):
    data = await state.get_data()
    t = await get_miniapp_tariff(data.get("tier", ""))
    months = int(data.get("months", 1))
    devices = int(data.get("devices", (t.devices if t else 1) or 1))
    promo = data.get("promo")
    email = data.get("email") or ""

    s = await get_settings()
    active = active_providers(s)
    if not active:
        await state.clear()
        kb = InlineKeyboardBuilder()
        kb.button(text="💎 К тарифам", callback_data="menu:subscribe")
        kb.button(text="💬 Поддержка", url=s.support_url or TG_SUPPORT_URL)
        kb.adjust(1)
        await msg_for.answer(
            text=(
                "⚠️ <b>Оплата временно недоступна.</b>\n\n"
                "Платёжный сервис сейчас не отвечает. Попробуйте позже "
                "или напишите в поддержку."
            ),
            reply_markup=kb.as_markup(),
        )
        return

    promo_obj = None
    if promo:
        promo_obj, _ = await validate_promo(
            promo, msg_for.from_user.id, months_key(months)
        )
    amount, pricing = _order_amount(data, t, promo_obj)

    gateway = data.get("gateway")
    if gateway not in active:
        gateway = active[0] if len(active) == 1 else None
    method = data.get("payment")
    if gateway and method not in provider_methods(gateway):
        method = None

    await state.set_state(BuyFSM.payment)
    await state.update_data(gateway=gateway, payment=method)

    promo_line = f"\n🎟 Промокод: <code>{promo}</code>" if promo else ""
    email_line = f"\n📧 Чек на: <code>{email}</code>" if email else ""
    benefit_line = (
        f"\n🎉 Выгода за срок: {_rub(pricing['benefit'])} ₽"
        if pricing["benefit"]
        else ""
    )
    prompt = (
        "Выберите способ и нажмите «Оплатить»."
        if gateway
        else "Выберите платёжную систему."
    )
    sent = await msg_for.answer(
        text=(
            "💳 <b>Способ оплаты</b>\n\n"
            f"Тариф «{t.name if t else '—'}» · {months_label(months)} · {devices} устр.\n"
            f"К оплате: <b>{_rub(amount)} ₽</b>{benefit_line}{promo_line}{email_line}\n\n"
            f"{prompt}"
        ),
        reply_markup=_payment_kb(active, gateway, method),
    )
    await state.update_data(payment_msg=sent.message_id)


@router.callback_query(F.data.startswith("buy:gw:"))
async def buy_gateway_pick(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    gid = callback.data.split(":")[2]
    active = active_providers(await get_settings())
    if gid not in active:
        await callback.answer("Платёжная система недоступна", show_alert=True)
        return
    data = await state.get_data()
    method = data.get("payment")
    if method not in provider_methods(gid):
        method = None
    await state.update_data(gateway=gid, payment=method)
    msg_id = data.get("payment_msg")
    if msg_id:
        try:
            await callback.bot.edit_message_reply_markup(
                callback.message.chat.id,
                msg_id,
                reply_markup=_payment_kb(active, gid, method),
            )
        except Exception:
            pass


@router.callback_query(F.data.startswith("buy:pay:"))
async def buy_payment_pick(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    pid = callback.data.split(":")[2]
    active = active_providers(await get_settings())
    data = await state.get_data()
    gateway = data.get("gateway")
    if not gateway:
        if len(active) == 1:
            gateway = active[0]
        else:
            await callback.answer("Сначала выберите платёжную систему", show_alert=True)
            return
    if gateway not in active or pid not in provider_methods(gateway):
        await callback.answer("Способ оплаты недоступен", show_alert=True)
        return
    await state.update_data(gateway=gateway, payment=pid)

    # отмечаем выбор прямо в сообщении шага оплаты, ничего лишнего не шлём
    msg_id = data.get("payment_msg")
    if msg_id:
        try:
            await callback.bot.edit_message_reply_markup(
                callback.message.chat.id,
                msg_id,
                reply_markup=_payment_kb(active, gateway, pid),
            )
        except Exception:
            pass


@router.callback_query(F.data == "buy:checkout")
async def buy_checkout(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    data = await state.get_data()
    t = await get_miniapp_tariff(data.get("tier", ""))
    if not t:
        await state.clear()
        await callback.message.answer("⚠️ Тариф не найден. Оформите заказ заново.")
        return

    months = int(data.get("months", 1))
    devices = int(data.get("devices", (t.devices or 1)))
    traffic_gb = data.get("traffic_gb", t.base_gb)
    lte_gb = data.get("lte_gb", t.lte_gb)
    promo = data.get("promo")
    pid = data.get("payment")
    is_gift = bool(data.get("gift", False))
    plan_key = months_key(months)

    s = await get_settings()
    active = active_providers(s)
    gateway = data.get("gateway")
    if gateway not in active:
        gateway = active[0] if len(active) == 1 else None
    if not gateway:
        if not active:
            await callback.answer("Оплата временно недоступна", show_alert=True)
        else:
            await callback.answer("Сначала выберите платёжную систему", show_alert=True)
        return
    methods = provider_methods(gateway)
    if pid not in methods:
        pid = methods[0] if methods else "sbp"
    pay_label = f"{_method_label(pid)} · {gateway.capitalize()}"

    promo_obj = None
    if promo:
        promo_obj, promo_err = await validate_promo(
            promo, callback.from_user.id, plan_key
        )
        if promo_err or not promo_obj:
            await state.clear()
            await callback.message.answer(
                f"⚠️ {promo_err or 'Промокод больше не действует'}. "
                "Оформите заказ заново — без промокода или с другим кодом."
            )
            return

    amount, pricing = _order_amount(data, t, promo_obj)
    email = (data.get("email") or "").strip()

    # email мог потеряться (старое сообщение, перезапуск) — спросим заново
    if not EMAIL_RE.match(email):
        await _ask_email(callback.message, state)
        return

    if amount > MAX_TRANSACTION_RUB:
        kb = InlineKeyboardBuilder()
        kb.button(text="⬅️ Изменить срок", callback_data=f"buy:tier:{t.key}")
        kb.button(text="💎 К тарифам", callback_data="menu:subscribe")
        kb.adjust(1)
        await callback.message.answer(
            text=(
                "⚠️ <b>Сумма заказа выше лимита</b>\n\n"
                f"Итог: <b>{_rub(amount)} ₽</b>, а одна транзакция не может быть "
                f"больше <b>{MAX_TRANSACTION_RUB:,.0f} ₽</b>.\n\n"
                "Уменьшите срок подписки или параметры тарифа и оформите заказ заново."
            ),
            reply_markup=kb.as_markup(),
        )
        return

    # реферальный баланс — покажем, сколько доступно списать
    u = await get_user(callback.from_user.id)
    bonus = float(u.referral_balance or 0) if u else 0.0
    bonus_line = (
        f"\n💰 Реферальный бонус: <b>{bonus:,.2f} ₽</b> — будет списан при оплате"
        if bonus > 0
        else ""
    )

    kb = InlineKeyboardBuilder()
    kb.button(text="💎 Подписка", callback_data="menu:subscribe")
    kb.button(text="👥 Реф. программа", callback_data="menu:referral")
    kb.adjust(1)

    # итог заказа — важное сообщение: очищаем хвосты визарда и оставляем его отдельно
    for mid in (data.get("payment_msg"), data.get("step_msg")):
        if mid:
            try:
                await callback.bot.delete_message(callback.message.chat.id, mid)
            except Exception:
                pass

    await state.clear()
    title = "🎁 <b>Подарочный заказ</b>" if is_gift else "🧾 <b>Итог заказа</b>"
    await callback.message.answer(
        text=(
            f"{title}\n\n"
            f"Тариф: <b>{t.name}</b>\n"
            f"Срок: <b>{months_label(months)}</b>\n"
            f"Устройств: <b>{devices}</b>\n"
            f"Способ оплаты: <b>{pay_label}</b>\n"
            f"Чек на: <code>{email}</code>"
            + (f"\nПромокод: <code>{promo}</code>" if promo else "")
            + bonus_line + "\n\n"
            f"К оплате: <b>{_rub(amount)} ₽</b>\n"
            "🔄 Создаём платёж..."
        ),
        reply_markup=InlineKeyboardBuilder().button(
            text="⏳ Подождите",
            callback_data="buy:checking",
        ).adjust(1).as_markup(),
    )

    try:
        from database import create_payment
        result = await create_payment(
            callback.from_user.id,
            plan_key,
            amount,
            pid or "sbp",
            user_email=email,
            provider=gateway,
        )

        # Резервируем промокод под конкретный заказ. Если не вышло —
        # помечаем платёж неудачным, чтобы не висел в истории.
        if promo_obj:
            reserved = await reserve_promo(
                promo_obj.code, callback.from_user.id, result["order_id"]
            )
            if not reserved:
                from database import SessionMaker, Payment
                from sqlalchemy import update
                async with SessionMaker() as session:
                    await session.execute(
                        update(Payment)
                        .where(Payment.order_id == result["order_id"])
                        .values(status="failed")
                    )
                    await session.commit()
                await callback.message.answer(
                    "⚠️ Промокод уже использован или закончился. "
                    "Оформите заказ заново без промокода."
                )
                return

        # Метаданные в том же формате, что пишет мини-приложение:
        # plan_key — ключ срока из plans, plan_id — тариф из miniapp_tariffs.
        # По ним сайт/вебхук активирует подписку и Remnawave.
        from database import SessionMaker, Payment
        from sqlalchemy import update
        import json
        meta = {
            "plan_key": plan_key,
            "plan_id": t.key,
            "months": months,
            "devices": devices,
            "traffic_gb": traffic_gb,
            "lte_gb": lte_gb,
            "is_gift": is_gift,
            "gift": is_gift,
            "buyer_id": callback.from_user.id,
            "payment_method": pid or "sbp",
            "provider": result.get("provider", gateway),
            "source": "bot",
        }
        if promo_obj:
            meta["promo_code"] = promo_obj.code
            if promo_obj.kind == "unlimited":
                meta.update({"unlimited": True, "traffic_gb": None, "lte_gb": None})
        async with SessionMaker() as session:
            await session.execute(
                update(Payment)
                .where(Payment.order_id == result["order_id"])
                .values(meta=json.dumps(meta))
            )
            await session.commit()

        await callback.message.answer(
            text=(
                "✅ <b>Счёт на оплату создан</b>\n\n"
                f"💰 Сумма: {amount:.2f}₽\n"
                f"🆔 ID платежа: {result['payment_id']}\n\n"
                "После оплаты нажмите «Проверить оплату».\n"
                + (
                    f"\n🎁 Ссылка для друга (отправьте после оплаты):\n"
                    f"https://t.me/{settings.bot_username}?start=gift_{result['order_id']}\n"
                    if is_gift else ""
                )
                +
                f"🔗 <a href=\"{result['payment_url']}\">{result['payment_url']}</a>"
            ),
            reply_markup=InlineKeyboardBuilder().button(
                text="🔍 Проверить оплату",
                callback_data=(
                    f"buy:verify:{result.get('provider', gateway)}:{result['payment_id']}"
                ),
            ).adjust(1).as_markup(),
            parse_mode="HTML",
        )
    except PaymentUnavailable:
        await callback.message.answer(
            text=(
                "⚠️ <b>Оплата временно недоступна.</b>\n\n"
                "Платёжный сервис сейчас не отвечает. Попробуйте позже "
                "или напишите в поддержку."
            ),
            reply_markup=InlineKeyboardBuilder().button(
                text="💎 К тарифам", callback_data="menu:subscribe"
            ).button(
                text="💬 Поддержка", url=TG_SUPPORT_URL
            ).adjust(1).as_markup(),
        )
    except Exception as e:
        await callback.message.answer(
            text=(
                "⚠️ <b>Не удалось создать платёж</b>\n\n"
                f"Причина: <code>{e}</code>\n\n"
                "Попробуйте ещё раз чуть позже или обратитесь в поддержку."
            ),
            reply_markup=InlineKeyboardBuilder().button(
                text="💎 К тарифам", callback_data="menu:subscribe"
            ).adjust(1).as_markup(),
        )


@router.callback_query(F.data == "buy:checking")
async def buy_checking(callback: CallbackQuery, state: FSMContext):
    """Показываем сообщение ожидания создания платежа"""
    await callback.answer()
    await callback.message.answer(
        text="⏳ Создаём платёж...",
        reply_markup=InlineKeyboardBuilder().button(
            text="⏳ Подождите",
            callback_data="buy:checking"
        ).adjust(1).as_markup(),
    )


@router.callback_query(F.data.startswith("buy:verify:"))
async def buy_verify(callback: CallbackQuery, state: FSMContext):
    """Проверяем статус платежа у выбранного провайдера."""
    await callback.answer()
    parts = callback.data.split(":")
    if len(parts) >= 4:
        provider_id, payment_id = parts[2], parts[3]
    else:
        provider_id, payment_id = None, parts[2]

    # Проверяем статус платежа в БД бота
    from database import SessionMaker, Payment, Subscription
    from sqlalchemy import or_, select, update
    from datetime import datetime, timedelta

    conditions = []
    if provider_id in (None, "platega"):
        conditions.append(Payment.platega_id == payment_id)
    if provider_id in (None, "rollypay"):
        conditions.append(Payment.rollypay_id == payment_id)

    async with SessionMaker() as session:
        result = await session.execute(
            select(Payment).where(or_(*conditions))
        )
        payment = result.scalar_one_or_none()

    if not payment:
        await callback.message.answer("❌ Платёж не найден")
        return

    verify_cb = (
        f"buy:verify:{getattr(payment, 'provider', None) or provider_id or 'platega'}:{payment_id}"
    )

    if payment.status == "created":
        # Автоподтверждение без вебхука — только в тестовом режиме.
        sandbox = (
            settings.ROLLYPAY_USE_SANDBOX
            if getattr(payment, "provider", "platega") == "rollypay"
            else settings.PLATEGA_USE_SANDBOX
        )
        if not sandbox:
            await callback.message.answer(
                text=(
                    "⏳ Платёж ещё не подтверждён. Подождите пару секунд "
                    "и попробуйте снова."
                ),
                reply_markup=InlineKeyboardBuilder().button(
                    text="🔍 Проверить",
                    callback_data=verify_cb,
                ).adjust(1).as_markup(),
            )
            return

    if payment.status == "paid" or payment.status == "created":
        was_created = payment.status == "created"
        # Для sandbox: сразу переводим в paid
        if was_created:
            async with SessionMaker() as session:
                await session.execute(
                    update(Payment)
                    .where(Payment.id == payment.id)
                    .values(status="paid")
                )
                await session.commit()

        # Определяем план/устройства/длительность — ДО ветки с подпиской,
        # чтобы переменные были доступны в любом случае
        import json
        try:
            meta = json.loads(payment.meta) if payment.meta else {}
        except Exception:
            meta = {}
        plan_key = meta.get("plan_key", "1m")
        devices_limit = meta.get("devices", 3)

        # Промокод использован успешно — фиксируем это для лимитов.
        if payment.order_id:
            await set_promo_redemption(payment.order_id, "paid")

        from database import get_plan
        plan_obj = await get_plan(plan_key)
        days = plan_obj.days if plan_obj else 30

        # Создаём подписку только один раз и только по «мок»-платежу бота:
        # реальные платежи сайта уже активируют подписку в вебхуке.
        from database import mark_notified
        apply_subscription = False
        if was_created and not meta.get("gift"):
            apply_subscription = await mark_notified(
                f"payment_applied:{payment.id}",
                "subscription",
                callback.from_user.id,
            )
        if apply_subscription:
            async with SessionMaker() as session:
                existing = await session.execute(
                    select(Subscription)
                    .where(
                        Subscription.user_id == callback.from_user.id,
                        Subscription.status != "cancelled",
                        Subscription.expires_at > datetime.utcnow(),
                    )
                    .order_by(Subscription.expires_at.desc())
                    .limit(1)
                )
                current = existing.scalar_one_or_none()
                base = max(datetime.utcnow(), current.expires_at) if current else datetime.utcnow()
                session.add(Subscription(
                    user_id=callback.from_user.id,
                    plan=plan_key,
                    status="active",
                    devices=int(devices_limit or 3),
                    started_at=datetime.utcnow(),
                    expires_at=base + timedelta(days=days),
                ))
                await session.commit()

        # Уведомление об активации: сайт — только если он включён.
        s = await get_settings()
        if meta.get("gift"):
            gift_link = (
                f"https://t.me/{settings.bot_username}?start=gift_{payment.order_id}"
                if payment.order_id else ""
            )
            text = (
                "🎁 <b>Подарок оплачен!</b>\n\n"
                "Отправьте эту ссылку другу, чтобы он активировал подписку:\n"
                f"{gift_link}"
            )
        else:
            text = await build_purchase_text(callback.from_user.id, float(payment.amount))
        kb = subscription_kb(s)
        await callback.message.answer(text=text, reply_markup=kb, parse_mode="HTML")

        # Лог владельцу (воркер тоже увидит платёж, поэтому ключ общий).
        from database import mark_notified
        if await mark_notified(f"payment_paid:{payment.id}", "payment_paid", callback.from_user.id):
            from database import get_user
            user = await get_user(callback.from_user.id)
            plan_label = plan_obj.name if plan_obj else plan_key
            await send_admin(
                callback.bot,
                build_payment_admin(
                    user,
                    amount=float(payment.amount),
                    kind="subscription",
                    plan_label=plan_label,
                ),
                kind="purchase",
            )
    elif payment.status == "pending":
        await callback.message.answer(
            text="⏳ Платёж ещё не подтверждён. Подождите пару секунд и попробуйте снова.",
            reply_markup=InlineKeyboardBuilder().button(
                text="🔍 Проверить",
                callback_data=verify_cb
            ).adjust(1).as_markup(),
        )
    else:
        if payment.order_id:
            await set_promo_redemption(payment.order_id, "failed")
        await callback.message.answer(f"❌ Статус платежа: {payment.status}")


@router.callback_query(F.data == "menu:promo")
async def promo_menu(callback: CallbackQuery):
    await callback.answer()
    if await _assistant_guard(callback):
        return
    kb = InlineKeyboardBuilder()
    kb.button(text="💎 К тарифам", callback_data="menu:subscribe")
    kb.button(text=f"💬 {TG_SUPPORT_LABEL}", url=TG_SUPPORT_URL)
    kb.adjust(1)
    await _swap(
        callback,
        text=(
            "🎁 <b>Промокоды</b>\n\n"
            "Промокод вводится на шаге 3 оформления подписки — после выбора тарифа "
            "и количества устройств.\n\n"
            "Если у вас есть код, просто отправьте его боту в этом шаге. "
            "Актуальные акции публикуем в канале."
        ),
        kb=_back_to_menu_kb(),
    )


# ========= INFO =========

@router.callback_query(F.data == "menu:info")
async def info_menu(callback: CallbackQuery):
    await callback.answer()
    s = await get_settings()
    kb = InlineKeyboardBuilder()
    show_site = site_visible(s)
    app = miniapp_url(s)
    site_link = (settings.site_url or settings.web_api_url).strip()
    web = site_link if show_site and site_link.startswith("http") else None
    if app:
        kb.button(text="🚀 Открыть приложение", web_app=WebAppInfo(url=app))
    elif web:
        kb.button(text="🌐 Личный кабинет на сайте", url=web)
    kb.button(text=f"💬 {TG_SUPPORT_LABEL}", url=s.support_url or TG_SUPPORT_URL)
    for slug, label in DOC_BUTTONS:
        kb.button(text=label, callback_data=f"legal:{slug}:0")
    kb.adjust(1)
    trial_line = (
        f"• Пробный период — {s.trial_days} дн. бесплатно, без привязки карты\n"
        if s.trial_enabled
        else ""
    )
    if app:
        site_block = (
            "🔐 <b>Кабинет в приложении</b> — управление устройствами, рефералы, "
            "история и подарки. Открывается из бота в один клик.\n\n"
        )
    elif show_site and web:
        site_block = (
            "🔐 <b>Кабинет на сайте</b> — управление устройствами, рефералы, история и подарки. "
            "Войти можно через этого бота в один клик.\n\n"
        )
    else:
        site_block = (
            "🛠 <b>Управление</b> — через меню бота. Часть разделов "
            "(например, устройства) пока в разработке.\n\n"
        )
    await callback.message.answer(
        text=(
            "ℹ️ <b>INFO</b>\n\n"
            f"{get_brand(callback.bot, s)[0]} — {s.bot_tagline}.\n\n"
            "⚡️ <b>Что важно знать:</b>\n"
            "• Тарифы — от LITE до ULTRA, трафик до безлимитного\n"
            "• Подписка — от одного месяца, чем дольше срок, тем выгоднее\n"
            f"{trial_line}"
            "• До 10 устройств в одной подписке\n"
            "• Партнёрская программа — 40% с платежей приглашённых\n\n"
            f"{site_block}"
            f"💬 Вопросы — в поддержку: {s.support_url or TG_SUPPORT_URL}"
        ),
        reply_markup=kb.as_markup(),
    )


# ========= LEGAL =========

def _legal_kb(slug: str, page: int, pages: int):
    kb = InlineKeyboardBuilder()
    if pages > 1:
        if page > 0:
            kb.button(text="◀️ Назад", callback_data=f"legal:{slug}:{page - 1}")
        kb.button(text=f"{page + 1} / {pages}", callback_data="legal:noop")
        if page < pages - 1:
            kb.button(text="Далее ▶️", callback_data=f"legal:{slug}:{page + 1}")
    for s, label in DOC_BUTTONS:
        if s != slug:
            kb.button(text=label, callback_data=f"legal:{s}:0")
    kb.button(text="ℹ️ В INFO", callback_data="menu:info")
    kb.adjust(3, 1, 1, 1)
    return kb.as_markup()


@router.callback_query(F.data == "legal:noop")
async def legal_noop(callback: CallbackQuery):
    await callback.answer()


@router.callback_query(F.data.startswith("legal:"))
async def legal_doc(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    parts = callback.data.split(":")
    slug = parts[1] if len(parts) > 1 else ""
    page = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0

    title, pages = get_doc(slug)
    if not title or not pages:
        await callback.message.answer("⚠️ Документ не найден.")
        return
    page = min(max(0, page), len(pages) - 1)

    header = f"📄 <b>{title}</b>\n\n"
    try:
        await callback.message.edit_text(
            header + pages[page],
            reply_markup=_legal_kb(slug, page, len(pages)),
            disable_web_page_preview=True,
        )
    except Exception:
        await callback.message.answer(
            header + pages[page],
            reply_markup=_legal_kb(slug, page, len(pages)),
            disable_web_page_preview=True,
        )


# ========= УСТРОЙСТВА =========

@router.callback_query(F.data == "menu:devices")
async def devices_menu(callback: CallbackQuery):
    """Список устройств. В no-site режиме удаление честно «в разработке»."""
    await callback.answer()
    s = await get_settings()
    app = miniapp_url(s)
    kb = InlineKeyboardBuilder()

    if app:
        kb.button(text="🛠 Управление устройствами", web_app=WebAppInfo(url=f"{app}/devices"))

    from web_client import fetch_vpn_overview
    overview = await fetch_vpn_overview(callback.from_user.id)
    configured = bool(overview and overview.get("configured") and overview.get("linked"))
    devices = (overview or {}).get("devices") or {}
    items = devices.get("items") or []
    limit = devices.get("limit")

    if configured:
        lines = ["📱 <b>Мои устройства</b>", ""]
        if items:
            for index, device in enumerate(items, 1):
                name = device.get("deviceModel") or device.get("platform") or "Устройство"
                lines.append(f"{index}. <b>{name}</b>")
        else:
            lines.append("Пока не подключено ни одного устройства.")
        if limit:
            lines.append("")
            lines.append(f"👥 Занято: <b>{len(items)} из {limit}</b>")
        text = "\n".join(lines)
    elif app:
        text = (
            "📱 <b>Мои устройства</b>\n\n"
            "Управление устройствами доступно в мини-приложении."
        )
    else:
        text = (
            "📱 <b>Мои устройства</b>\n\n"
            "Управление устройствами в боте пока <b>в разработке</b>."
        )

    if not app:
        if items:
            for index, device in enumerate(items[:8], 1):
                hwid = str(device.get("hwid") or index)
                kb.button(
                    text=f"🗑 Удалить устройство {index}",
                    callback_data=f"dev:remove:{hwid[:40]}",
                )
        kb.button(text="⬅️ Назад", callback_data="menu:main")
    kb.adjust(1)
    await _swap(callback, text=text, kb=kb.as_markup())


@router.callback_query(F.data.startswith("dev:"))
async def devices_stub(callback: CallbackQuery):
    await callback.answer(
        "Удаление устройств в боте пока в разработке",
        show_alert=True,
    )


@router.callback_query(F.data.startswith("auth:"))
async def handle_auth_callback(callback: CallbackQuery):
    s = await get_settings()
    if not site_visible(s):
        await callback.answer("Функция временно недоступна", show_alert=True)
        return
    parts = callback.data.split(":", 2)
    if len(parts) < 3:
        await callback.answer("Неверные данные", show_alert=True)
        return

    action = parts[1]
    code = parts[2]
    approved = (action == "yes")
    user_id = callback.from_user.id
    username = callback.from_user.username

    api_url = f"{settings.web_api_url}/api/auth/telegram/confirm"
    headers = {
        "x-bot-secret": settings.telegram_auth_secret,
        "Content-Type": "application/json",
    }
    payload = {
        "code": code,
        "approved": approved,
        "tgId": user_id,
        "tgUsername": username,
    }

    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(api_url, json=payload, headers=headers) as resp:
                data = await resp.json()
                if resp.status == 200:
                    if approved:
                        await callback.message.edit_text(
                            text="✅ <b>Авторизация подтверждена!</b>\n\nМожете вернуться на сайт — вас автоматически перенаправит в личный кабинет."
                        )
                    else:
                        await callback.message.edit_text(
                            text="❌ <b>Авторизация отклонена.</b>"
                        )
                else:
                    err = data.get("error", "Unknown error")
                    await callback.message.edit_text(
                        text=f"⚠️ Ошибка авторизации: {err}"
                    )
    except Exception as e:
        await callback.message.edit_text(
            text=f"⚠️ Не удалось связаться с сайтом: {e}"
        )
    await callback.answer()


@router.message(Command("menu"))
async def cmd_menu(message: Message):
    await send_main_menu(message)


@router.callback_query(F.data == "menu:lang")
async def menu_lang(callback: CallbackQuery):
    """Переключение языка интерфейса: RU ↔ EN."""
    from i18n import EN, toggle_lang

    lang = await toggle_lang(callback.from_user.id)
    await callback.answer(
        "Language: English" if lang == EN else "Язык: русский", show_alert=False
    )
    await send_main_menu(callback.message)


@router.callback_query(F.data == "menu:back")
async def back_to_menu(callback: CallbackQuery):
    await callback.answer()
    await send_main_menu(callback.message)


@router.callback_query(F.data == "menu:main")
async def main_menu(callback: CallbackQuery):
    await callback.answer()
    await send_main_menu(callback.message)


@router.callback_query(F.data == "menu:gifts")
async def gifts_menu(callback: CallbackQuery, state: FSMContext):
    """Подарить подписку — запуск покупки с флагом gift."""
    await callback.answer()
    if await _assistant_guard(callback):
        return
    await state.clear()
    await state.update_data(gift=True)
    await _swap(
        callback,
        text=(
            "🎁 <b>Подарить подписку</b>\n\n"
            "Выберите тариф — получатель активирует подарок по ссылке.\n\n"
            "<b>Шаг 1 из 3</b> — выберите тариф:"
        ),
        kb=await _kb_tariffs(),
    )


@router.callback_query(F.data.startswith("menu:"))
async def handle_menu(callback: CallbackQuery):
    section = callback.data.split(":")[1]
    await callback.answer()
    s = await get_settings()
    await callback.message.answer(
        text=get_stub_text(SECTION_NAMES.get(section, section)),
        reply_markup=main_menu_keyboard(s),
    )
