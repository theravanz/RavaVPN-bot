"""Тексты юридических документов для бота.

Документы утверждены 12.12.2026. Исполнитель — Администрация сервиса
RAVACONNECT, контакт поддержки — @ravaconnecthelp.
"""

import html
import re

from pathlib import Path

_LEGAL_DIR = Path(__file__).resolve().parent / "legal"


def _load(name: str) -> str:
    return (_LEGAL_DIR / name).read_text(encoding="utf-8")


PRIVACY_MD = _load("privacy-policy.md")
OFFER_MD = _load("user-agreement.md")
REFUND_MD = _load("refund-policy.md")

DOC_META = {
    "privacy": ("Политика конфиденциальности", PRIVACY_MD),
    "offer": ("Пользовательское соглашение (публичная оферта)", OFFER_MD),
    "refund": ("Политика возвратов", REFUND_MD),
}

DOC_BUTTONS = [
    ("privacy", "📄 Политика конфиденциальности"),
    ("offer", "📜 Пользовательское соглашение"),
    ("refund", "💸 Политика возвратов"),
]


def _inline(text: str) -> str:
    text = html.escape(text)
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2">\1</a>', text)
    return text


def _render(md: str) -> list[str]:
    sections: list[list[str]] = []
    current: list[str] = []
    for line in md.splitlines():
        if line.startswith("## ") and current:
            sections.append(current)
            current = [line]
        else:
            current.append(line)
    if current:
        sections.append(current)

    pages: list[str] = []
    for section in sections:
        out: list[str] = []
        i = 0
        while i < len(section):
            line = section[i]
            if line.strip().startswith("|"):
                rows: list[str] = []
                while i < len(section) and section[i].strip().startswith("|"):
                    rows.append(section[i])
                    i += 1
                cells_rows: list[list[str]] = []
                for row in rows:
                    cells = [c.strip() for c in row.strip().strip("|").split("|")]
                    if cells and all(re.fullmatch(r":?-{2,}:?", c or "-") for c in cells):
                        continue
                    cells_rows.append(cells)
                if cells_rows:
                    out.append("<b>" + " · ".join(_inline(c) for c in cells_rows[0]) + "</b>")
                    for cells in cells_rows[1:]:
                        out.append("• " + " · ".join(_inline(c) for c in cells))
                continue
            stripped = line.strip()
            if stripped.startswith("# "):
                out.append("<b>" + _inline(stripped[2:]) + "</b>")
            elif stripped.startswith("## "):
                out.append("\n<b>" + _inline(stripped[3:]) + "</b>")
            elif stripped.startswith("### "):
                out.append("\n<b>" + _inline(stripped[4:]) + "</b>")
            elif stripped.startswith("- "):
                out.append("• " + _inline(stripped[2:]))
            elif stripped:
                out.append(_inline(stripped))
            i += 1
        text = "\n".join(x for x in out if x != "").strip()
        if text:
            pages.append(text)

    final: list[str] = []
    for page in pages:
        if len(page) <= 3800:
            final.append(page)
            continue
        chunk = ""
        for para in page.split("\n\n"):
            if chunk and len(chunk) + len(para) + 2 > 3800:
                final.append(chunk.strip())
                chunk = para
            else:
                chunk += ("\n\n" if chunk else "") + para
        if chunk.strip():
            final.append(chunk.strip())

    # Склеиваем короткие разделы в страницы до ~3500 символов:
    # так документ листается за 2–4 экрана, а не за 11–13.
    merged: list[str] = []
    for page in final:
        if merged and len(merged[-1]) + len(page) + 2 <= 3500:
            merged[-1] += "\n\n" + page
        else:
            merged.append(page)
    return merged


def get_doc(slug: str) -> tuple[str | None, list[str]]:
    meta = DOC_META.get(slug)
    if not meta:
        return None, []
    title, md = meta
    return title, _render(md)
