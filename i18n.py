"""Английский перевод клиентского интерфейса.

Язык хранится у пользователя (`users.lang`). Перевод применяется на уровне
исходящих сообщений бота: тексты и подписи кнопок заменяются по словарю.
Админка и служебные сообщения остаются на русском: у админов язык `ru`.
"""

from __future__ import annotations

import logging

from aiogram.client.session.aiohttp import AiohttpSession

log = logging.getLogger(__name__)

RU = "ru"
EN = "en"

_lang_cache: dict[int, str] = {}

# Фрагменты перевода. Применяются от длинных к коротким.
FRAGMENTS: dict[str, str] = {
    # --- главное меню и навигация ---
    "🌐 Change language (EN)": "🌐 Change language (RU)",
    "Защитник ваших интернет-прав": "Defender of your internet rights",
    "🌎 <b>Локации в подписке:</b>": "🌎 <b>Locations in your subscription:</b>",
    "<b>Выберите действие:</b>": "<b>Choose an action:</b>",
    "🚧 Раздел <b>": "🚧 Section <b>",
    "</b> в разработке.\n\nСкоро здесь появится функционал 😉": (
        "</b> is under construction.\n\nSoon there will be new features 😉"
    ),
    "Написать в поддержку": "Contact support",
    "↩️ Главное меню": "↩️ Main menu",
    "⬅️ Изменить срок": "⬅️ Change term",
    "⬅️ К тарифам": "⬅️ To plans",
    "↩️ Другой тариф": "↩️ Other plan",
    "⬅️ Назад": "⬅️ Back",
    "◀️ Назад": "◀️ Back",
    "Далее ▶️": "Next ▶️",
    "Дальше: срок →": "Next: term →",
    "Пропустить →": "Skip →",
    "✅ Оплатить": "✅ Pay",
    "✅ Да, войти": "✅ Yes, sign in",
    "❌ Нет, отменить": "❌ No, cancel",
    "💎 К тарифам": "💎 To plans",
    "💬 Поддержка": "💬 Support",
    "🔁 Повторить": "🔁 Retry",
    "⏳ Подождите": "⏳ Please wait",
    "🔍 Проверить оплату": "🔍 Check payment",
    "🔍 Проверить": "🔍 Check",
    "🚀 Открыть приложение": "🚀 Open app",
    "🛠 Управление устройствами": "🛠 Manage devices",
    "🔗 Подключиться": "🔗 Connect",
    "📋 Скопировать ссылку": "📋 Copy link",
    "🎁 Подарить подписку": "🎁 Gift a subscription",
    "🔁 Продлить": "🔁 Renew",
    "🔄 Автопродление": "🔄 Auto-renew",
    "💎 Подписка": "💎 Subscription",
    "👥 Реф. программа": "👥 Referral program",
    "🎁 Промокод": "🎁 Promo code",
    "🚀 Хочу свой VPN": "🚀 I want my own VPN",
    "🌐 Открыть на сайте": "🌐 Open on website",
    "🌐 Личный кабинет на сайте": "🌐 Website account",
    "📱 Мои устройства": "📱 My devices",
    "💳 Завершить оплату": "💳 Complete payment",
    "❓ Не получается?": "❓ Need help?",
    "💰 Продлить подписку": "💰 Renew subscription",
    "ℹ️ В INFO": "ℹ️ Back to INFO",
    "🔗 Указать ссылку на пак": "🔗 Set pack link",
    "🔗 Заменить пак": "🔗 Replace pack",
    "🔄 Обновить из Telegram": "🔄 Refresh from Telegram",
    "🗑 Забыть пак": "🗑 Forget pack",
    "Выключить сайт для клиентов": "Disable site for clients",
    "Включить сайт для клиентов": "Enable site for clients",

    # --- названия тарифов и сроков ---
    "1 месяц": "1 month",
    "3 месяца": "3 months",
    "6 месяцев": "6 months",
    "12 месяцев": "12 months",
    "1 год": "1 year",
    "1 день": "1 day",
    "3 дня": "3 days",
    "месяца": "months",
    "месяцев": "months",
    "мес.": "mo.",
    "₽/мес": "₽/mo",
    " устр.": " dev.",
    "устр.": "dev.",
    "· выгода ": "· save ",
    "выгода ": "save ",
    " дн. ": " d ",
    "дн.": "d",
    " ч.": " h",
    "ГБ": "GB",
    "ТБ": "TB",
    "1 ТБ": "1 TB",
    " из ": " of ",
    "Карта (Intl)": "Card (Intl)",
    "СБП": "SBP",
    "Карта": "Card",
    "Крипта": "Crypto",
    "не выбран": "not selected",
    "Хочу свой VPN": "I want my own VPN",
    "Реферальная программа": "Referral program",
    "Рулетка": "Roulette",
    "Подписка": "Subscription",

    # --- подписка ---
    "💳 <b>Подписка ": "💳 <b>Subscription ",
    "ℹ️ Статус: 🟢 <b>Активна</b>": "ℹ️ Status: 🟢 <b>Active</b>",
    "💎 Тариф: ": "💎 Plan: ",
    "📅 Действует до: ": "📅 Valid until: ",
    "🕓 Осталось: ": "🕓 Left: ",
    "💻 Лимит устройств: ": "💻 Device limit: ",
    "⚠️ Продление — ": "⚠️ Renewal — ",
    " в месяц. Если не продлить, подписка будет приостановлена.": (
        " per month. If you do not renew, the subscription will be paused."
    ),
    "<i>Управление устройствами в боте пока в разработке — кнопка ниже сообщит об этом.</i>": (
        "<i>Device management in the bot is still under construction — "
        "the button below will tell you.</i>"
    ),
    "💎 <b>Оформление подписки</b>": "💎 <b>Subscription checkout</b>",
    "Тарифы и цены — как в приложении. Подписка — от одного месяца, чем дольше срок, тем выгоднее.": (
        "Plans and prices are the same as in the app. The minimum term is one month; "
        "the longer the term, the better the price."
    ),
    "🔁 <b>Продление подписки</b>": "🔁 <b>Renew subscription</b>",
    "Выберите тариф — новый срок прибавится к текущей подписке.": (
        "Choose a plan — the new term is added to your current subscription."
    ),
    "🎁 <b>Подарить подписку</b>": "🎁 <b>Gift a subscription</b>",
    "Выберите тариф — получатель активирует подарок по ссылке.": (
        "Choose a plan — the recipient activates the gift by link."
    ),
    "Выберите тариф:": "Choose a plan:",
    "<b>Шаг 1 из 3</b> — выберите тариф:": "<b>Step 1 of 3</b> — choose a plan:",
    "<b>Шаг 2 из 3</b> — выберите срок:": "<b>Step 2 of 3</b> — choose a term:",
    "🎁 <b>Шаг 3 из 4</b> — промокод.": "🎁 <b>Step 3 of 4</b> — promo code.",
    "📧 <b>Шаг 4 из 4</b> — email для чека.": "📧 <b>Step 4 of 4</b> — receipt email.",
    "Если у вас есть промокод — отправьте его следующим сообщением. Нет — нажмите «Пропустить».": (
        "If you have a promo code, send it in the next message. If not, tap “Skip”."
    ),
    "Отправь другой промокод или нажми «Пропустить».": (
        "Send another promo code or tap “Skip”."
    ),
    "Укажите действующий адрес электронной почты — на него придёт чек, и по нему можно будет восстановить платёж.": (
        "Enter a valid email address — the receipt goes there, and you can use it "
        "to recover the payment."
    ),
    "Отправьте email одним сообщением.": "Send the email in one message.",
    "⚠️ Похоже, это не email. Отправьте адрес в формате <code>name@example.com</code>.": (
        "⚠️ This does not look like an email. Send an address like "
        "<code>name@example.com</code>."
    ),
    "Тариф «": "Plan «",
    "» · ": "» · ",
    "💳 <b>Способ оплаты</b>": "💳 <b>Payment method</b>",
    "К оплате: ": "Total: ",
    "🎟 Промокод: ": "🎟 Promo code: ",
    "📧 Чек на: ": "📧 Receipt to: ",
    "🎉 Выгода за срок: ": "🎉 Term saving: ",
    "💰 Реферальный бонус: ": "💰 Referral bonus: ",
    " — будет списан при оплате": " — will be applied at payment",
    "Выберите способ и нажмите «Оплатить».": "Choose a method and tap “Pay”.",
    "🧾 <b>Итог заказа</b>": "🧾 <b>Order summary</b>",
    "🎁 <b>Подарочный заказ</b>": "🎁 <b>Gift order</b>",
    "Тариф: <b>": "Plan: <b>",
    "Срок: <b>": "Term: <b>",
    "Устройств: <b>": "Devices: <b>",
    "Способ оплаты: <b>": "Payment method: <b>",
    "Чек на: <code>": "Receipt to: <code>",
    "Промокод: <code>": "Promo code: <code>",
    "🔄 Создаём платёж...": "🔄 Creating a payment...",
    "⏳ Создаём платёж...": "⏳ Creating a payment...",
    "✅ <b>Счёт на оплату создан</b>": "✅ <b>Payment invoice created</b>",
    "Выберите платёжную систему.": "Choose a payment system.",
    "Сначала выберите платёжную систему": "Choose a payment system first",
    "Платёжная система недоступна": "Payment system is unavailable",
    "Способ оплаты недоступен": "Payment method is unavailable",
    "💰 Сумма: ": "💰 Amount: ",
    "🆔 ID платежа: ": "🆔 Payment ID: ",
    "После оплаты нажмите «Проверить оплату».": "After payment, tap “Check payment”.",
    "⚠️ <b>Оплата временно недоступна.</b> Попробуйте позже или напишите в поддержку.": (
        "⚠️ <b>Payment is temporarily unavailable.</b> Try later or contact support."
    ),
    "⚠️ <i>Оплата временно недоступна — попробуйте позже или напишите в поддержку.</i>": (
        "⚠️ <i>Payment is temporarily unavailable — try later or contact support.</i>"
    ),
    "⚠️ <b>Оплата временно недоступна.</b>": "⚠️ <b>Payment is temporarily unavailable.</b>",
    "Платёжный сервис сейчас не отвечает. Попробуйте позже или напишите в поддержку.": (
        "The payment service does not respond. Try later or contact support."
    ),
    "⚠️ <b>Не удалось создать платёж</b>": "⚠️ <b>Could not create the payment</b>",
    "Причина: <code>": "Reason: <code>",
    "Попробуйте ещё раз чуть позже или обратитесь в поддержку.": (
        "Try again a little later or contact support."
    ),
    "⚠️ <b>Сумма заказа выше лимита</b>": "⚠️ <b>Order amount is over the limit</b>",
    "Итог: <b>": "Total: <b>",
    ", а одна транзакция не может быть больше <b>": (
        ", and one transaction can not exceed <b>"
    ),
    "Уменьшите срок подписки или параметры тарифа и оформите заказ заново.": (
        "Reduce the term or plan options and place the order again."
    ),
    "❌ Платёж не найден": "❌ Payment not found",
    "⏳ Платёж ещё не подтверждён. Подождите пару секунд и попробуйте снова.": (
        "⏳ The payment is not confirmed yet. Wait a few seconds and try again."
    ),
    "❌ Статус платежа: ": "❌ Payment status: ",
    "⚠️ Тариф не найден. Начните заново.": "⚠️ Plan not found. Start again.",
    "⚠️ Тариф не найден. Оформите заказ заново.": "⚠️ Plan not found. Place the order again.",
    "Тариф недоступен": "Plan is unavailable",
    "Сборка CUSTOM": "CUSTOM build",
    "📶 Трафик: ": "📶 Traffic: ",
    "📡 Выделенный канал: ": "📡 Dedicated channel: ",
    "💻 Устройств: ": "💻 Devices: ",
    "🌍 Серверов: ": "🌍 Servers: ",
    "Итого: ": "Total: ",
    "<i>Настройте параметры и выберите срок.</i>": (
        "<i>Set the options and choose a term.</i>"
    ),
    "· Выделенный канал": "· Dedicated channel",

    # --- рефералы ---
    "👥 <b>Реферальная программа</b>": "👥 <b>Referral program</b>",
    "Приглашайте друзей — вы получаете <b>40%</b> от каждого их платежа на партнёрский баланс.": (
        "Invite friends — you get <b>40%</b> of each payment they make to your partner balance."
    ),
    "🔗 Ваша ссылка:": "🔗 Your link:",
    "💰 Баланс: ": "💰 Balance: ",
    "Балансом можно оплатить подписку или подарок — при покупке он применится автоматически.": (
        "You can pay for a subscription or gift with this balance — "
        "it is applied automatically at checkout."
    ),
    "👥 Приглашено: ": "👥 Invited: ",
    " · оплатили: ": " · paid: ",
    "👥 Статистика приглашённых появится позже.": (
        "👥 Referral stats will appear later."
    ),
    "🎉 Вас пригласил <b>": "🎉 You were invited by <b>",
    "</b>! Приятного пользования": "</b>! Enjoy using",
    "⚠️ Ссылка недействительна — пригласивший не найден.": (
        "⚠️ Invalid link — the inviter was not found."
    ),

    # --- промокоды, INFO ---
    "🎁 <b>Промокоды</b>": "🎁 <b>Promo codes</b>",
    "Промокод вводится на шаге 3 оформления подписки — после выбора тарифа и количества устройств.": (
        "You enter a promo code in step 3 of checkout — after you choose the plan "
        "and the number of devices."
    ),
    "Если у вас есть код, просто отправьте его боту в этом шаге. Актуальные акции публикуем в канале.": (
        "If you have a code, send it to the bot in that step. "
        "We publish current offers in the channel."
    ),
    "Пустой промокод": "Empty promo code",
    "Промокод не найден или отключён": "Promo code not found or disabled",
    "Срок действия промокода истёк": "The promo code has expired",
    "Промокод больше не действует": "The promo code is no longer valid",
    "Промокод не действует для этого тарифа": "The promo code is not valid for this plan",
    "Вы уже использовали этот промокод": "You have already used this promo code",
    "Оформите заказ заново — без промокода или с другим кодом.": (
        "Place the order again — without the promo code or with another code."
    ),
    "Промокод уже использован или закончился.": (
        "The promo code is already used or has run out."
    ),
    "Оформите заказ заново без промокода.": "Place the order again without the promo code.",
    "🔐 <b>Кабинет в приложении</b> — управление устройствами, рефералы, история и подарки. Открывается из бота в один клик.": (
        "🔐 <b>Account in the app</b> — manage devices, referrals, history and gifts. "
        "Open it from the bot in one tap."
    ),
    "🔐 <b>Кабинет на сайте</b> — управление устройствами, рефералы, история и подарки. Войти можно через этого бота в один клик.": (
        "🔐 <b>Account on the website</b> — manage devices, referrals, history and gifts. "
        "Sign in through this bot in one tap."
    ),
    "🛠 <b>Управление</b> — через меню бота. Часть разделов (например, устройства) пока в разработке.": (
        "🛠 <b>Management</b> — through the bot menu. Some sections (for example, "
        "devices) are still under construction."
    ),
    "• Пробный период — ": "• Trial period — ",
    " дн. бесплатно, без привязки карты": " days free, no card required",
    "⚡️ <b>Что важно знать:</b>": "⚡️ <b>Good to know:</b>",
    "• Тарифы — от LITE до ULTRA, трафик до безлимитного": (
        "• Plans from LITE to ULTRA, traffic up to unlimited"
    ),
    "• Подписка — от одного месяца, чем дольше срок, тем выгоднее": (
        "• Subscription from one month; longer terms cost less"
    ),
    "• До 10 устройств в одной подписке": "• Up to 10 devices in one subscription",
    "• Партнёрская программа — 40% с платежей приглашённых": (
        "• Partner program — 40% of invited users' payments"
    ),
    "💬 Вопросы — в поддержку:": "💬 Questions — contact support:",

    # --- устройства ---
    "📱 <b>Мои устройства</b>": "📱 <b>My devices</b>",
    "Управление устройствами доступно в мини-приложении.": (
        "Device management is available in the mini app."
    ),
    "Управление устройствами в боте пока <b>в разработке</b>.": (
        "Device management in the bot is still <b>under construction</b>."
    ),
    "Пока не подключено ни одного устройства.": "No devices are connected yet.",
    "👥 Занято: <b>": "👥 Used: <b>",
    "Удаление устройств в боте пока в разработке": (
        "Device removal in the bot is still under construction"
    ),
    "Функция временно недоступна": "The feature is temporarily unavailable",
    "Неверные данные": "Invalid data",
    "⚠️ Документ не найден.": "⚠️ Document not found.",
    "📄 Политика конфиденциальности": "📄 Privacy policy",
    "📜 Пользовательское соглашение": "📜 User agreement",
    "💸 Политика возвратов": "💸 Refund policy",

    # --- вход через сайт ---
    "🔐 <b>Подтвердите авторизацию на сайте</b>": (
        "🔐 <b>Confirm website sign-in</b>"
    ),
    "Код входа: <code>": "Sign-in code: <code>",
    "Вы запрашивали вход в": "Did you request sign-in to",
    "✅ <b>Авторизация подтверждена!</b>": "✅ <b>Sign-in confirmed!</b>",
    "Можете вернуться на сайт — вас автоматически перенаправит в личный кабинет.": (
        "You can return to the website — you will be redirected to your account."
    ),
    "❌ <b>Авторизация отклонена.</b>": "❌ <b>Sign-in declined.</b>",
    "⚠️ Ошибка авторизации: ": "⚠️ Sign-in error: ",
    "⚠️ Не удалось связаться с сайтом: ": "⚠️ Could not reach the website: ",

    # --- уведомления клиенту ---
    "✅ <b>Оплата получена</b>": "✅ <b>Payment received</b>",
    "Подписка активируется в течение пары минут.": (
        "The subscription activates within a few minutes."
    ),
    "💎 Подписка <b>": "💎 Subscription <b>",
    " активна": " is active",
    "📱 Лимит устройств: <b>": "📱 Device limit: <b>",
    "Управляйте подпиской и устройствами в приложении.": (
        "Manage your subscription and devices in the app."
    ),
    "Управление подпиской — в меню бота.": "Manage your subscription in the bot menu.",
    "Управление устройствами в боте пока <b>в разработке</b>: соответствующие кнопки честно сообщат об этом.": (
        "Device management in the bot is still <b>under construction</b>: "
        "the buttons will tell you."
    ),
    "✅ <b>Баланс пополнен</b>": "✅ <b>Balance topped up</b>",
    "💰 Зачислено: ": "💰 Added: ",
    "💳 Текущий баланс: ": "💳 Current balance: ",
    "Подписку можно продлить в приложении.": "You can renew your subscription in the app.",
    "Подписку можно продлить в меню бота.": (
        "You can renew your subscription in the bot menu."
    ),
    "🔥 <b>Похоже, оплата не дошла</b>": "🔥 <b>It looks like the payment did not arrive</b>",
    "Платёж на <b>": "Payment of <b>",
    " ₽</b> ещё ждёт вас, завершите его одним кликом.": (
        " ₽</b> is still waiting for you. Complete it in one tap."
    ),
    "🔥 <b>Похоже, оплата криптой не завершилась</b>": (
        "🔥 <b>It looks like the crypto payment did not finish</b>"
    ),
    "Счёт действует час. Попробуйте ещё раз картой, через СБП, криптой или звёздами Telegram (+10 % к пополнению).": (
        "The invoice is valid for one hour. Try again with a card, SBP, crypto "
        "or Telegram Stars (+10% to the top-up)."
    ),
    "Если с оплатой что-то не так, напишите в ": (
        "If something is wrong with the payment, contact "
    ),
    "поддержку": "support",
    "🔌 <b>Новое устройство в подписке</b>": "🔌 <b>New device in your subscription</b>",
    "Новое устройство": "New device",
    "Устройство": "Device",
    "👥 Свободно слотов: <b>": "👥 Free slots: <b>",
    "Если это не вы, удалите устройство в меню «Мои устройства».": (
        "If this is not you, remove the device in “My devices”."
    ),
    "<i>Раздел управления устройствами в боте пока в разработке.</i>": (
        "<i>Device management in the bot is still under construction.</i>"
    ),
    " закончится ": " ends ",
    "Чтобы <b>": "For <b>",
    " продлился сам, пополните баланс до ": (
        " to renew automatically, top up your balance to "
    ),
    "сегодня в ": "today at ",
    "завтра в ": "tomorrow at ",
    " МСК": " MSK",
    "С <b>": "With <b>",
    " на балансе включится LITE,": " on the balance, LITE starts,",
    "ГБ в месяц на одно устройство. Без денег на балансе VPN отключится.": (
        "GB per month for one device. Without money on the balance, VPN turns off."
    ),
    " можно купить сразу.": " can be bought now.",
    "🔥 <b>Остался час ": "🔥 <b>One hour left of ",
    "\n\nПосле <b>": "\n\nAfter <b>",
    "МСК</b>": "MSK</b>",
    " продлится, если на балансе <b>": " renews if your balance has <b>",
    "₽</b>. С <b>": "₽</b>. With <b>",
    "₽</b> включится LITE, без денег VPN отключится.": (
        "₽</b>, LITE starts; without money VPN turns off."
    ),
    "⛔ <b>Подписка закончилась, VPN отключён.</b>": (
        "⛔ <b>The subscription has ended, VPN is off.</b>"
    ),
    "Чтобы продолжить, пополните баланс и выберите тариф в приложении.\nVPN оставили только для оплаты: включите его и откройте мини-приложение": (
        "To continue, top up your balance and choose a plan in the app.\n"
        "VPN is kept only for payment: turn it on and open the mini app"
    ),
    "Чтобы продолжить, пополните баланс и выберите тариф в меню бота.\nVPN оставили только для оплаты: включите его и откройте меню бота": (
        "To continue, top up your balance and choose a plan in the bot menu.\n"
        "VPN is kept only for payment: turn it on and open the bot menu"
    ),
}


def _translate_text(text: str) -> str:
    if not text:
        return text
    for ru, en in sorted(FRAGMENTS.items(), key=lambda item: len(item[0]), reverse=True):
        text = text.replace(ru, en)
    return text


def _translate_markup(markup) -> None:
    rows = getattr(markup, "inline_keyboard", None)
    if not rows:
        return
    for row in rows:
        for button in row:
            label = getattr(button, "text", None)
            if isinstance(label, str) and label:
                button.text = _translate_text(label)


async def get_lang(tg_id: int | None) -> str:
    """Язык пользователя. Неизвестный или служебный чат — русский."""
    if not isinstance(tg_id, int) or tg_id <= 0:
        return RU
    cached = _lang_cache.get(tg_id)
    if cached:
        return cached
    try:
        from database import get_user

        user = await get_user(tg_id)
        lang = (getattr(user, "lang", None) or RU) if user else RU
    except Exception:  # noqa: BLE001
        lang = RU
    lang = EN if lang == EN else RU
    _lang_cache[tg_id] = lang
    return lang


async def set_lang(tg_id: int, lang: str) -> str:
    lang = EN if lang == EN else RU
    _lang_cache[tg_id] = lang
    from database import SessionMaker, User

    async with SessionMaker() as session:
        user = await session.get(User, tg_id)
        if user:
            user.lang = lang
            await session.commit()
    return lang


async def toggle_lang(tg_id: int) -> str:
    current = await get_lang(tg_id)
    return await set_lang(tg_id, RU if current == EN else EN)


class TranslatingSession(AiohttpSession):
    """Переводит исходящие сообщения клиентам с русским текстом."""

    async def make_request(self, bot, method, timeout=None):
        try:
            chat_id = getattr(method, "chat_id", None)
            lang = await get_lang(chat_id)
            if lang == EN:
                text = getattr(method, "text", None)
                if isinstance(text, str):
                    method.text = _translate_text(text)
                caption = getattr(method, "caption", None)
                if isinstance(caption, str):
                    method.caption = _translate_text(caption)
                markup = getattr(method, "reply_markup", None)
                if markup is not None:
                    _translate_markup(markup)
        except Exception as exc:  # noqa: BLE001
            log.debug("translate skipped: %s", exc)
        return await super().make_request(bot, method, timeout)
