from database import Settings


def get_brand(target_bot, s) -> tuple[str, str]:
    from config import settings as cfg
    default_name = (s.bot_name if s and getattr(s, "bot_name", None) else "RavaVPN")
    default_user = cfg.bot_username
    if target_bot is None:
        return default_name, default_user
    try:
        from bot import bot as main_bot, BOT_META
        name, uname = BOT_META.get(target_bot.id, ("", ""))
        return name or default_name, uname or default_user
    except Exception:
        return default_name, default_user

def get_main_menu_text(s: Settings, target_bot=None) -> str:
    locations = "\n".join(f"▫️ {line}" for line in s.locations.splitlines() if line.strip())
    return (
        f"👾 <b>{get_brand(target_bot, s)[0]}</b> — {s.bot_tagline}\n\n"
        f"🌎 <b>Локации в подписке:</b>\n{locations}\n\n"
        f"<b>Выберите действие:</b>"
    )


def get_stub_text(button_name: str) -> str:
    return f"🚧 Раздел <b>{button_name}</b> в разработке.\n\nСкоро здесь появится функционал 😉"

