from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.types import WebAppInfo

from database import Settings
from notifications import miniapp_url


# ========= ЮЗЕРСКОЕ МЕНЮ =========
MODE_ASSISTANT = "assistant"  # бот — только помощник сайту: авторизация и ссылки


def main_menu_keyboard(s: Settings):
    kb = InlineKeyboardBuilder()
    show_site = bool(getattr(s, "site_enabled", True))
    mode = getattr(s, "bot_mode", "hybrid")
    app = miniapp_url(s)

    if app:
        # Первая кнопка — запуск мини-приложения (личный кабинет в Telegram).
        # Мини-приложение — отдельный интерфейс: работает всегда, независимо
        # от видимости веб-сайта и от режима работы бота.
        kb.button(text="🚀 Открыть приложение", web_app=WebAppInfo(url=app))

    if mode == MODE_ASSISTANT:
        if show_site:
            # режим «помощник сайту»: вся функциональность — на сайте
            kb.button(text="🌐 Открыть личный кабинет", url=_site_url(s))
        if show_site or app:
            kb.button(text="ℹ️ INFO", callback_data="menu:info")
        kb.adjust(1)
        return kb.as_markup()

    # hybrid и autonomous: у бота всегда есть его собственное меню.
    # Выключение сайта скрывает только ссылки на сайт, но не разделы бота.
    kb.button(text="💎 Подписка", callback_data="menu:subscribe")
    kb.button(text="👥 Реф. программа", callback_data="menu:referral")
    if s.roulette_enabled:
        kb.button(text="🎲 Рулетка", callback_data="menu:roulette")
    kb.button(text="🎁 Промокод", callback_data="menu:promo")
    kb.button(text="ℹ️ INFO", callback_data="menu:info")
    if getattr(s, "own_vpn_enabled", True):
        kb.button(text="🚀 Хочу свой VPN", callback_data="menu:own_vpn")
    kb.button(text="🌐 Change language (EN)", callback_data="menu:lang")
    kb.adjust(1, 1, 2, 2, 1, 1)
    return kb.as_markup()


def _site_url(s: Settings | None = None) -> str:
    from config import settings
    # Адрес берётся из БД (site_url) или из env (SITE_URL / WEB_API_URL).
    if s is not None:
        custom = (getattr(s, "site_url", "") or "").strip()
        if custom:
            return custom if custom.startswith("http") else f"https://{custom}"
    url = (settings.site_url or settings.web_api_url).strip()
    return url.rstrip("/")


# ========= АДМИНКА =========
def admin_main_kb():
    kb = InlineKeyboardBuilder()
    kb.button(text="📊 Статистика", callback_data="adm:stats")
    kb.button(text="🧭 Режим работы бота", callback_data="adm:mode")
    kb.button(text="⚙️ Кастомизация (конфиг)", callback_data="adm:custom")
    kb.button(text="💳 Платёжные системы", callback_data="adm:payments")
    kb.button(text="👥 Работа с пользователями и подписками", callback_data="adm:users")
    kb.button(text="🏦 Вывод средств", callback_data="adm:withdraw")
    kb.button(text="💰 Пополнить баланс", callback_data="adm:topup")
    kb.button(text="🎲 Доп. функции", callback_data="adm:extra")
    kb.button(text="📨 Рассылка", callback_data="adm:broadcast")
    kb.button(text="📈 UTM Метки", callback_data="adm:utm")
    kb.button(text="🌐 Веб-панель сайта", callback_data="adm:webpanel")
    kb.button(text="➡️ В меню бота", callback_data="adm:exit")
    kb.adjust(1)
    return kb.as_markup()


def payments_admin_kb(s: Settings, configured: dict[str, bool]):
    """Экран платёжных систем: по кнопке на шлюз + статус ключей из env."""
    kb = InlineKeyboardBuilder()
    for pid, title in (("platega", "Platega"), ("rollypay", "Rollypay")):
        default = pid == "platega"
        enabled = bool(getattr(s, f"{pid}_enabled", default))
        flag = "✅" if enabled else "❌"
        env_mark = "" if configured.get(pid) else " ⚠️ нет ключей"
        kb.button(
            text=f"{flag} {title}{env_mark}",
            callback_data=f"adm:pay:toggle:{pid}",
        )
    kb.button(text="⬅️ Назад", callback_data="adm:main")
    kb.adjust(1)
    return kb.as_markup()


def back_kb(target: str = "adm:main"):
    kb = InlineKeyboardBuilder()
    kb.button(text="⬅️ Назад", callback_data=target)
    return kb.as_markup()


def custom_menu_kb(s: Settings):
    kb = InlineKeyboardBuilder()
    kb.button(text="✏️ Изменить название", callback_data="cus:name")
    kb.button(text="🌎 Локации", callback_data="cus:locations")
    kb.button(text="💰 Изменить цену", callback_data="cus:prices")
    kb.button(text="🛒 Тарифы мини-аппа", callback_data="cus:ma")
    kb.button(text="🎁 Промокоды", callback_data="cus:promos")
    kb.button(
        text=f"🌐 Сайт для клиентов: {'✅ вкл' if getattr(s, 'site_enabled', True) else '❌ выкл'}",
        callback_data="cus:site",
    )
    kb.button(
        text=(
            f"😀 Эмодзи-пак: "
            f"{'✅ ' + str(getattr(s, 'emoji_pack_name', '') or 'вкл') if getattr(s, 'emoji_enabled', False) else '❌ выкл'}"
        ),
        callback_data="cus:emoji",
    )
    kb.button(text="🧩 Главное меню", callback_data="cus:stub")
    kb.button(text="🔗 Ссылка подписки", callback_data="cus:stub")
    kb.button(
        text=f"📨 Маркетинговые сообщения: {'Вкл.' if s.marketing_enabled else 'Выкл.'}",
        callback_data="cus:marketing",
    )
    kb.button(text="🎁 Пробная подписка", callback_data="cus:trial")
    kb.button(text="📢 Изменить канал", callback_data="cus:channel")
    kb.button(
        text=f"📢 Обязательная подписка: ❌ выкл",
        callback_data="cus:stub",
    )
    kb.button(text="👨‍💻 Изменить техподдержку", callback_data="cus:support")
    logs_label = f"ID {s.logs_channel}" if s.logs_channel else "ЛС владельцу"
    kb.button(text=f"🔔 Логи: {logs_label}", callback_data="cus:logs")
    kb.button(text="💳 Платёжные системы", callback_data="adm:payments")
    kb.button(text="🕓 Часовой пояс", callback_data="cus:tz")
    kb.button(
        text=f"🖼 Картинка главного меню: {'✅ есть' if s.main_menu_photo_id else '❌ нет'}",
        callback_data="cus:photo",
    )
    kb.button(
        text=f"🎰 Рулетка: {'✅ вкл' if s.roulette_enabled else '❌ выкл'}",
        callback_data="cus:tgl:roulette_enabled",
    )
    kb.button(
        text=f"🎁 Подарки клиентам: {'✅ вкл' if s.gifts_enabled else '❌ выкл'}",
        callback_data="cus:tgl:gifts_enabled",
    )
    kb.button(
        text=f"🚀 Хочу свой VPN: {'✅ вкл' if getattr(s, 'own_vpn_enabled', True) else '❌ выкл'}",
        callback_data="cus:tgl:own_vpn_enabled",
    )
    kb.button(text="➡️ Назад", callback_data="adm:main")
    kb.adjust(1)
    return kb.as_markup()


def prices_menu_kb(plans):
    """plans — только продаваемые (is_active=True)."""
    kb = InlineKeyboardBuilder()
    for p in plans:
        kb.button(text=f"💰 {p.name}", callback_data=f"cus:price:{p.key}")
    kb.button(text="📱 Устройство при покупке/продлении", callback_data="cus:price:dev_month")
    kb.button(text="➕ Устройство при добавлении к активной", callback_data="cus:price:dev_day")
    kb.button(text="⬅️ Назад", callback_data="cus:back")
    kb.adjust(1)
    return kb.as_markup()


def trial_kb(enabled: bool, days: int):
    kb = InlineKeyboardBuilder()
    kb.button(
        text="🚫 Выключить пробную подписку" if enabled else "✅ Включить пробную подписку",
        callback_data="cus:trial:toggle",
    )
    for d in (1, 2, 3, 5, 7):
        mark = "✅" if (enabled and days == d) else ""
        kb.button(text=f"{mark} {d} день" if d == 1 else f"{mark} {d} дня", callback_data=f"cus:trial:days:{d}")
    kb.button(text="⬅️ Назад", callback_data="cus:back")
    kb.adjust(1, 2, 2, 1, 1)
    return kb.as_markup()


def marketing_kb(enabled: bool):
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Включить" if not enabled else "❌ Выключить", callback_data="cus:marketing:toggle")
    kb.button(text="⬅️ Назад", callback_data="cus:back")
    kb.adjust(1)
    return kb.as_markup()


def tz_kb(current: str):
    kb = InlineKeyboardBuilder()
    for h in range(-11, 13):
        label = f"UTC{h:+03d}:00"
        mark = "✅ " if label == current else ""
        kb.button(text=f"{mark}{label}", callback_data=f"cus:tz:{h:+d}")
    kb.button(text="⬅️ Назад", callback_data="cus:back")
    kb.adjust(3, 3, 3, 3, 3, 3, 3, 3, 1)
    return kb.as_markup()


def confirm_kb():
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Отправить", callback_data="bc:send")
    kb.button(text="❌ Отмена", callback_data="bc:cancel")
    kb.adjust(2)
    return kb.as_markup()


# ========= ПОЛЬЗОВАТЕЛИ =========
def users_menu_kb():
    kb = InlineKeyboardBuilder()
    kb.button(text="📋 Последние юзеры", callback_data="usr:list")
    kb.button(text="🔍 Найти юзера", callback_data="usr:search")
    kb.button(text="⬅️ Назад", callback_data="adm:main")
    kb.adjust(1)
    return kb.as_markup()


def user_card_kb(uid: int, banned: bool):
    kb = InlineKeyboardBuilder()
    kb.button(text="🎁 Выдать подписку", callback_data=f"usr:grant:{uid}")
    kb.button(text="🚫 Забанить" if not banned else "✅ Разбанить", callback_data=f"usr:ban:{uid}")
    kb.button(text="⬅️ К списку", callback_data="usr:menu")
    kb.adjust(1)
    return kb.as_markup()


def plan_kb(plans):
    """plans — продаваемые тарифы для ручной выдачи."""
    kb = InlineKeyboardBuilder()
    for p in plans:
        kb.button(text=f"⏰ {p.name}", callback_data=f"usr:plan:{p.key}")
    kb.button(text="❌ Отмена", callback_data="usr:menu")
    kb.adjust(1)
    return kb.as_markup()

def site_mode_kb(s: Settings):
    kb = InlineKeyboardBuilder()
    enabled = bool(getattr(s, "site_enabled", True))
    kb.button(
        text="❌ Выключить сайт для клиентов" if enabled else "✅ Включить сайт для клиентов",
        callback_data="cus:site:toggle",
    )
    kb.button(text="⬅️ Назад", callback_data="cus:back")
    kb.adjust(1)
    return kb.as_markup()


def emoji_kb(s: Settings):
    kb = InlineKeyboardBuilder()
    enabled = bool(getattr(s, "emoji_enabled", False))
    has_map = bool(getattr(s, "emoji_map", None))
    kb.button(
        text="❌ Выключить эмодзи" if enabled else "✅ Включить эмодзи",
        callback_data="cus:emoji:toggle",
    )
    kb.button(
        text="🔗 Указать ссылку на пак" if not has_map else "🔗 Заменить пак",
        callback_data="cus:emoji:link",
    )
    if has_map:
        kb.button(text="🔄 Обновить из Telegram", callback_data="cus:emoji:refresh")
        kb.button(text="🗑 Забыть пак", callback_data="cus:emoji:clear")
    kb.button(text="⬅️ Назад", callback_data="cus:back")
    kb.adjust(1)
    return kb.as_markup()


def logs_kb(s: Settings):
    kb = InlineKeyboardBuilder()
    kb.button(text="🏓 Отправить тестовый лог", callback_data="cus:logs:test")
    kb.button(text="⬅️ Назад", callback_data="cus:back")
    kb.adjust(1)
    return kb.as_markup()
