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
    attach_referral, ensure_referral_code, find_user_by_ref_code,
    get_plan, get_plans, get_settings, get_user, reserve_promo,
    set_promo_redemption, upsert_user, validate_promo,
)
from keyboards import main_menu_keyboard
from texts import get_brand, get_main_menu_text, get_stub_text
from web_client import fetch_web_stats, web_post
from notifications import (
    build_purchase_text,
    miniapp_url,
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


TG_SUPPORT_URL = "https://t.me/ravavpnhelp"
TG_SUPPORT_LABEL = "Написать в поддержку"

PAYMENT_METHODS = [
    ("sbp", "🅿️ Platega · СБП"),
    ("crypto", "🪙 Platega · Криптовалюта"),
    ("cispay", "💳 CISPay (скоро)"),
]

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

    created = await upsert_user(message.from_user.id, message.from_user.username)
    if created:
        await log_new_user(
            message.bot,
            message.from_user.id,
            message.from_user.username,
        )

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


# ========= ПОКУПКА ПОДПИСКИ: визард как на сайте (тариф → устройства → промокод → оплата) =========

class BuyFSM(StatesGroup):
    promo = State()          # ждём текст промокода
    payment = State()        # выбранный способ оплаты запоминаем в data


def _kb_back_to_plans():
    kb = InlineKeyboardBuilder()
    kb.button(text="← К тарифам", callback_data="menu:subscribe")
    kb.adjust(1)
    return kb.as_markup()


async def _kb_plans():
    kb = InlineKeyboardBuilder()
    plans = await get_plans()
    for p in plans:
        kb.button(text=f"{p.name} — {p.price:,.0f} ₽", callback_data=f"buy:plan:{p.key}")
    kb.adjust(1)
    return kb.as_markup()


@router.callback_query(F.data == "menu:subscribe")
async def subscribe_menu(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    if await _assistant_guard(callback):
        return
    await state.clear()

    # Проверяем активную подписку
    from database import get_active_subscription, get_plan
    from datetime import datetime

    sub = await get_active_subscription(callback.from_user.id)

    if sub:
        # Показываем управление существующей подпиской
        plan_obj = await get_plan(sub.plan)
        plan_name = plan_obj.name if plan_obj else sub.plan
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
        price = plan_obj.price if plan_obj else 250

        text = (
            f"💳 <b>Подписка {project_name}</b>\n\n"
            f"ℹ️ Статус: 🟢 <b>Активна</b>\n"
            f"🕓 Осталось: <b>{days_left} дн. {hours_left} ч.</b>\n"
            f"💻 Лимит устройств: <b>{sub.devices}</b>\n"
            f"📅 Действует до: <b>{sub.expires_at:%d.%m.%Y}</b>\n\n"
            f"⚠️ Продление — <b>{price:,.0f} ₽</b> за период. "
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
            "Покупка доступна от одного месяца. Трафик — <b>безлимитный</b>.\n\n"
            "<b>Шаг 1 из 3</b> — выберите тариф:"
        ),
        kb=await _kb_plans(),
    )


@router.callback_query(F.data.startswith("buy:plan:"))
async def buy_choose_devices(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    key = callback.data.split(":")[2]
    plan = await get_plan(key)
    if not plan:
        await callback.answer("Тариф не найден", show_alert=True)
        return

    await state.update_data(plan_key=key)
    s = await get_settings()
    kb = InlineKeyboardBuilder()
    n = 3
    kb.button(text="➖", callback_data=f"buy:dev:{key}:{n - 1}")
    kb.button(text=f"{n} устройства", callback_data="noop")
    kb.button(text="➕", callback_data=f"buy:dev:{key}:{n + 1}")
    kb.button(text="Дальше: промокод →", callback_data=f"buy:promo:{key}:{n}")
    kb.button(text="↩️ Другой тариф", callback_data="menu:subscribe")
    kb.adjust(3, 1, 1)

    extra = s.device_price_month
    await callback.message.edit_text(
        text=(
            f"💎 Тариф <b>{plan.name}</b> — {plan.price:,.0f} ₽\n\n"
            f"<b>Шаг 2 из 3</b> — количество устройств.\n"
            f"В базе — 3 устройства, каждое дополнительное +{extra:,.0f} ₽/мес."
        ),
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data.startswith("buy:dev:"))
async def buy_devices_step(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    _, _, key, n = callback.data.split(":")
    n = max(3, min(10, int(n)))
    kb = InlineKeyboardBuilder()
    kb.button(text="➖", callback_data=f"buy:dev:{key}:{n - 1}")
    kb.button(text=f"{n} {'устройство' if n == 3 else 'устройства' if n <= 4 else 'устройств'}", callback_data="noop")
    kb.button(text="➕", callback_data=f"buy:dev:{key}:{n + 1}")
    kb.button(text="Дальше: промокод →", callback_data=f"buy:promo:{key}:{n}")
    kb.button(text="↩️ Другой тариф", callback_data="menu:subscribe")
    kb.adjust(3, 1, 1)
    try:
        await callback.message.edit_reply_markup(reply_markup=kb.as_markup())
    except Exception:
        pass  # нажали слишком быстро, разметка уже такая


@router.callback_query(F.data.startswith("buy:promo:"))
async def buy_promo_step(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    _, _, key, n = callback.data.split(":")
    plan = await get_plan(key)
    await state.set_state(BuyFSM.promo)
    await state.update_data(plan_key=key, devices=int(n))
    kb = InlineKeyboardBuilder()
    kb.button(text="Пропустить →", callback_data=f"buy:method:{key}:{n}")
    kb.button(text="↩️ К устройствам", callback_data=f"buy:plan:{key}")
    kb.adjust(1)
    await callback.message.edit_text(
        text=(
            f"🎁 <b>Шаг 3 из 3</b> — промокод.\n\n"
            f"Тариф «{plan.name}» на {n} устройств выбран. "
            f"Если у вас есть промокод — отправьте его следующим сообщением. "
            f"Нет — нажмите «Пропустить»."
        ),
        reply_markup=kb.as_markup(),
    )
    await state.update_data(step_msg=callback.message.message_id)


@router.message(BuyFSM.promo, F.text)
async def buy_promo_input(message: Message, state: FSMContext):
    promo = message.text.strip()
    data = await state.get_data()
    key, n = data["plan_key"], data["devices"]
    plan = await get_plan(key)

    promo_obj, err = await validate_promo(promo, message.from_user.id, key)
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
    await _show_payment_step(message, state, plan, n, promo_obj.code)


@router.callback_query(F.data.startswith("buy:method:"))
async def buy_promo_skipped(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    _, _, key, n = callback.data.split(":")
    plan = await get_plan(key)
    await _show_payment_step(callback.message, state, plan, int(n), None)


async def _show_payment_step(msg_for: Message, state: FSMContext, plan, n: int, promo: str | None):
    await state.set_state(BuyFSM.payment)
    await state.update_data(payment=None, promo=promo)
    kb = InlineKeyboardBuilder()
    for pid, label in PAYMENT_METHODS:
        kb.button(text=label, callback_data=f"buy:pay:{pid}")
    kb.button(text="✅ К оплате", callback_data="buy:checkout")
    kb.adjust(1)
    promo_line = f"\n🎟 Промокод: <code>{promo}</code>" if promo else ""
    sent = await msg_for.answer(
        text=(
            f"💳 <b>Способ оплаты</b>\n\n"
            f"Тариф «{plan.name}» · {n} устройств{promo_line}\n\n"
            f"Выберите способ — и проверьте итог перед оплатой."
        ),
        reply_markup=kb.as_markup(),
    )
    await state.update_data(payment_msg=sent.message_id)


@router.callback_query(F.data.startswith("buy:pay:"))
async def buy_payment_pick(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    pid = callback.data.split(":")[2]
    data = await state.get_data()
    await state.update_data(payment=pid)
    label = dict(PAYMENT_METHODS).get(pid, pid)

    # отмечаем выбор прямо в сообщении шага оплаты, ничего лишнего не шлём
    msg_id = data.get("payment_msg")
    kb = InlineKeyboardBuilder()
    for p, lbl in PAYMENT_METHODS:
        kb.button(text=("✅ " if p == pid else "") + lbl, callback_data=f"buy:pay:{p}")
    kb.button(text="✅ К оплате", callback_data="buy:checkout")
    kb.adjust(1)
    if msg_id:
        try:
            await callback.bot.edit_message_reply_markup(
                callback.message.chat.id, msg_id, reply_markup=kb.as_markup()
            )
        except Exception:
            pass


@router.callback_query(F.data == "buy:checkout")
async def buy_checkout(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    data = await state.get_data()
    plan = await get_plan(data.get("plan_key", ""))
    n = data.get("devices", 3)
    promo = data.get("promo")
    pid = data.get("payment")
    is_gift = data.get("gift", False)
    pay_label = dict(PAYMENT_METHODS).get(pid, "не выбран")

    promo_obj = None
    if promo:
        if not plan:
            await state.clear()
            await callback.message.answer("⚠️ Тариф не найден. Оформите заказ заново.")
            return
        promo_obj, promo_err = await validate_promo(promo, callback.from_user.id, plan.key)
        if promo_err or not promo_obj:
            await state.clear()
            await callback.message.answer(
                f"⚠️ {promo_err or 'Промокод больше не действует'}. "
                "Оформите заказ заново — без промокода или с другим кодом."
            )
            return

    # итоговая сумма с учётом скидочных промокодов (unlimited цену не меняет)
    amount = float(plan.price) if plan else 0.0
    if promo_obj and promo_obj.kind == "percent":
        amount = round(amount * (1 - min(100.0, float(promo_obj.value)) / 100), 2)
    elif promo_obj and promo_obj.kind == "fixed":
        amount = max(0.0, round(amount - float(promo_obj.value), 2))

    # реферальный баланс — покажем, сколько доступно списать
    u = await get_user(callback.from_user.id)
    bonus = float(u.referral_balance or 0) if u else 0.0
    bonus_line = (
        f"\n💰 Реферальный бонус: <b>{bonus:,.2f} ₽</b> — будет списан при оплате"
        if bonus > 0 else ""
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
            f"Тариф: <b>{plan.name if plan else '—'}</b>\n"
            f"Устройств: <b>{n}</b>\n"
            f"Способ оплаты: <b>{pay_label}</b>"
            + (f"\nПромокод: <code>{promo}</code>" if promo else "")
            + bonus_line + "\n\n"
            "🔄 Создаём платёж в Platega..."
            f"<i>Ожидайте, ваш счёт составит {amount:.0f}₽</i>"
        ),
        reply_markup=InlineKeyboardBuilder().button(
            text="⏳ Подождите",
            callback_data="buy:checking"
        ).adjust(1).as_markup(),
    )

    try:
        from database import create_payment
        result = await create_payment(
            callback.from_user.id, plan.key, amount, pid or "sbp"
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

        # Сохраняем gift флаг (и devices) в метаданные платежа
        from database import SessionMaker, Payment
        from sqlalchemy import update
        import json
        async with SessionMaker() as session:
            await session.execute(
                update(Payment)
                .where(Payment.order_id == result['order_id'])
                .values(meta=json.dumps({
                    "plan_key": plan.key,
                    "devices": n,
                    "is_gift": is_gift,
                    "buyer_id": callback.from_user.id,
                    "payment_method": pid or "sbp",
                    **({"promo_code": promo_obj.code} if promo_obj else {}),
                    # безлимитный промокод: null в traffic_gb = без лимита
                    **(
                        {"unlimited": True, "traffic_gb": None, "lte_gb": None}
                        if promo_obj and promo_obj.kind == "unlimited"
                        else {}
                    ),
                }))
            )
            await session.commit()

        await callback.message.answer(
            text=(
                "✅ <b>Счёт Platega создан</b>\n\n"
                f"💰 Сумма: {plan.price:.2f}₽\n"
                f"🆔 ID платежа: {result['payment_id']}\n\n"
                "После оплаты нажмите «Проверить оплату».\n"
                f"🔗 <a href=\"{result['payment_url']}\">{result['payment_url']}</a>"
            ),
            reply_markup=InlineKeyboardBuilder().button(
                text="🔍 Проверить оплату",
                callback_data=f"buy:verify:{result['payment_id']}"
            ).adjust(1).as_markup(),
            parse_mode="HTML"
        )
    except Exception as e:
        await callback.message.answer(
            text=(
                "⚠️ <b>Не удалось создать платёж</b>\n\n"
                f"Причина: <code>{e}</code>\n\n"
                "Попробуйте ещё раз чуть позже или обратитесь в поддержку."
            ),
            reply_markup=InlineKeyboardBuilder().button(
                text="🔁 Повторить", callback_data="buy:checkout"
            ).adjust(1).as_markup(),
        )


@router.callback_query(F.data == "buy:checking")
async def buy_checking(callback: CallbackQuery, state: FSMContext):
    """Показываем сообщение ожидания создания платежа"""
    await callback.answer()
    await callback.message.answer(
        text="⏳ Идёт создание платежа в Platega...",
        reply_markup=InlineKeyboardBuilder().button(
            text="⏳ Подождите",
            callback_data="buy:checking"
        ).adjust(1).as_markup(),
    )


@router.callback_query(F.data.startswith("buy:verify:"))
async def buy_verify(callback: CallbackQuery, state: FSMContext):
    """Проверяем статус платежа в Platega"""
    await callback.answer()
    payment_id = callback.data.split(":")[2]

    # Проверяем статус платежа в БД бота
    from database import SessionMaker, Payment, Subscription
    from sqlalchemy import select, update
    from datetime import datetime, timedelta

    async with SessionMaker() as session:
        result = await session.execute(
            select(Payment).where(Payment.platega_id == payment_id)
        )
        payment = result.scalar_one_or_none()

    if not payment:
        await callback.message.answer("❌ Платёж не найден")
        return

    if payment.status == "paid" or payment.status == "created":
        was_created = payment.status == "created"
        # Для мока: сразу переводим в paid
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
        if was_created:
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
                callback_data=f"buy:verify:{payment_id}"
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
    web = settings.web_api_url if show_site and settings.web_api_url.startswith("http") else None
    if app:
        kb.button(text="🚀 Открыть приложение", web_app=WebAppInfo(url=app))
    elif web and "localhost" not in web:
        kb.button(text="🌐 Личный кабинет на сайте", url=web)
    kb.button(text=f"💬 {TG_SUPPORT_LABEL}", url=s.support_url or TG_SUPPORT_URL)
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
            "• Трафик — <b>безлимитный</b> на всех тарифах\n"
            "• Подписка — от одного месяца, чем дольше срок, тем выгоднее\n"
            f"{trial_line}"
            "• До 10 устройств в одной подписке\n"
            "• Партнёрская программа — 40% с платежей приглашённых\n\n"
            f"{site_block}"
            f"💬 Вопросы — в поддержку: {s.support_url or TG_SUPPORT_URL}"
        ),
        reply_markup=kb.as_markup(),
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
        kb=await _kb_plans(),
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
