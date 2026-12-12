"""Тарифы и цены для покупки в боте.

Источник данных — таблица ``miniapp_tariffs``: те же тарифы, цены,
лимиты устройств и скидки за длительность, что и в мини-приложении.
"""
from __future__ import annotations

import json
from typing import Any

from database import MiniappTariff

# Длительность → ключ тарифа, который ожидают сайт/вебхук и Remnawave.
MONTH_KEYS = {1: "1m", 3: "3m", 6: "6m", 12: "12m"}
MONTH_LABELS = {
    1: "1 месяц",
    3: "3 месяца",
    6: "6 месяцев",
    12: "12 месяцев",
}
MONTHS = tuple(MONTH_KEYS)

# Скидки как в mini_app/src/lib/tariffs.ts.
FIXED_DISCOUNTS: dict[str, dict[int, float]] = {
    "LITE": {3: 0.02, 6: 0.04, 12: 0.08},
    "BASIC": {3: 0.04, 6: 0.08, 12: 0.12},
    "PRO": {3: 0.05, 6: 0.10, 12: 0.16},
    "ULTRA": {3: 0.045, 6: 0.09, 12: 0.14},
}

# Запасные шаги CUSTOM, если в БД пусто (совпадают с сидами мини-аппа).
DEFAULT_TRAFFIC_STEPS = [
    {"label": "50", "gb": 50, "add": 0},
    {"label": "100", "gb": 100, "add": 50},
    {"label": "250", "gb": 250, "add": 135},
    {"label": "500", "gb": 500, "add": 235},
    {"label": "1 ТБ", "gb": 1024, "add": 345},
    {"label": "∞", "gb": None, "add": 480},
]
DEFAULT_LTE_STEPS = [
    {"label": "0", "gb": 0, "add": 0},
    {"label": "10", "gb": 10, "add": 45},
    {"label": "25", "gb": 25, "add": 105},
    {"label": "50", "gb": 50, "add": 180},
    {"label": "75", "gb": 75, "add": 255},
    {"label": "100", "gb": 100, "add": 315},
    {"label": "150", "gb": 150, "add": 475},
    {"label": "200", "gb": 200, "add": 630},
]


def months_key(months: int) -> str:
    return MONTH_KEYS.get(int(months), "1m")


def months_label(months: int) -> str:
    return MONTH_LABELS.get(int(months), f"{months} мес.")


def _steps(raw: str | None, fallback: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not raw:
        return list(fallback)
    try:
        data = json.loads(raw)
    except Exception:
        return list(fallback)
    if not isinstance(data, list):
        return list(fallback)
    steps: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        try:
            steps.append({
                "label": str(item.get("label", "")),
                "gb": None if item.get("gb") is None else int(item["gb"]),
                "add": float(item.get("add") or 0),
            })
        except (TypeError, ValueError):
            continue
    return steps or list(fallback)


def traffic_steps(t: MiniappTariff) -> list[dict[str, Any]]:
    return _steps(getattr(t, "traffic_steps", None), DEFAULT_TRAFFIC_STEPS)


def lte_steps(t: MiniappTariff) -> list[dict[str, Any]]:
    return _steps(getattr(t, "lte_steps", None), DEFAULT_LTE_STEPS)


def custom_range(t: MiniappTariff) -> tuple[float, float]:
    """Минимальная и максимальная цена сборки CUSTOM за месяц."""
    base = float(t.monthly_price or 0)
    traffic = traffic_steps(t)
    lte = lte_steps(t)
    traffic_add = traffic[-1]["add"] if traffic else 0.0
    lte_add = lte[-1]["add"] if lte else 0.0
    device_max = max(1, int(t.devices or 1))
    device_price = float(t.device_price or 0)
    return base, base + traffic_add + lte_add + (device_max - 1) * device_price


def custom_monthly(
    t: MiniappTariff,
    traffic_idx: int,
    lte_idx: int,
    devices: int,
) -> float:
    traffic = traffic_steps(t)
    lte = lte_steps(t)
    traffic_item = traffic[min(max(0, traffic_idx), len(traffic) - 1)]
    lte_item = lte[min(max(0, lte_idx), len(lte) - 1)]
    devices = min(max(1, int(devices)), max(1, int(t.devices or 1)))
    device_price = float(t.device_price or 0)
    return float(t.monthly_price or 0) + traffic_item["add"] + lte_item["add"] + (
        devices - 1
    ) * device_price


def discount_rate(
    plan_key: str,
    months: int,
    monthly: float,
    price_range: tuple[float, float],
) -> float:
    months = int(months)
    if months == 1:
        return 0.0

    if plan_key != "CUSTOM":
        return FIXED_DISCOUNTS.get(plan_key, {}).get(months, 0.0)

    low, high = price_range
    span = max(1.0, high - low)
    t = min(1.0, max(0.0, (monthly - low) / span))
    by_months = {
        3: 0.02 + 0.03 * t,
        6: 0.04 + 0.06 * t,
        12: 0.08 + 0.14933 * t,
    }
    return by_months.get(months, 0.0)


def price_breakdown(
    monthly: float,
    plan_key: str,
    months: int,
    price_range: tuple[float, float] | None = None,
) -> dict[str, Any]:
    """Полная сумма, выгода и итог — как в мини-приложении."""
    months = int(months)
    full = float(monthly) * months
    rate = discount_rate(plan_key, months, float(monthly), price_range or (monthly, monthly))
    benefit = round(full * rate)
    return {
        "full": int(round(full)),
        "benefit": int(benefit),
        "total": int(round(full - benefit)),
        "rate": rate,
    }


def tariff_monthly(t: MiniappTariff, *, traffic_idx: int = 0, lte_idx: int = 0, devices: int | None = None) -> float:
    if t.key == "CUSTOM":
        return custom_monthly(t, traffic_idx, lte_idx, devices or 1)
    return float(t.monthly_price or 0)


def traffic_label(gb: int | None) -> str:
    return "∞" if gb is None else f"{gb} ГБ"


def lte_label(gb: int | None) -> str:
    return "нет" if gb is None else f"{gb} ГБ"
