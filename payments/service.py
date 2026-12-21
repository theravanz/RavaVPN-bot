"""Сервис платежей: выбор активного провайдера и создание платежа."""

from __future__ import annotations

from config import settings
from .base import CreatePaymentInput, CreatePaymentResult, PaymentProvider, PaymentProviderError
from .platega import PlategaProvider
from .rollypay import RollypayProvider

PROVIDERS: dict[str, PaymentProvider] = {
    "platega": PlategaProvider(),
    "rollypay": RollypayProvider(),
}

PROVIDER_TITLES = {"platega": "Platega", "rollypay": "Rollypay"}


def max_transaction_rub() -> float:
    try:
        value = float(settings.PAYMENT_MAX_TRANSACTION_RUB)
        return value if value > 0 else 10_000.0
    except (TypeError, ValueError):
        return 10_000.0


def get_provider(provider_id: str) -> PaymentProvider:
    provider = PROVIDERS.get((provider_id or "").strip().lower())
    if not provider:
        raise PaymentProviderError(f"Неизвестный платёжный провайдер: {provider_id}")
    return provider


def configured_providers() -> list[str]:
    """Провайдеры, у которых заданы ключи и URL в env."""
    return [pid for pid, provider in PROVIDERS.items() if provider.configured()]


def _flag_enabled(s, provider_id: str) -> bool:
    if provider_id == "rollypay":
        return bool(getattr(s, "rollypay_enabled", False))
    return bool(getattr(s, "platega_enabled", True))


def active_providers(s) -> list[str]:
    """Активны: флаг в settings включён И ключи в env заданы."""
    return [
        pid
        for pid, provider in PROVIDERS.items()
        if provider.configured() and _flag_enabled(s, pid)
    ]


def provider_methods(provider_id: str) -> list[str]:
    try:
        return get_provider(provider_id).methods()
    except PaymentProviderError:
        return []


async def create_payment(provider_id: str, data: CreatePaymentInput) -> CreatePaymentResult:
    provider = get_provider(provider_id)
    if not provider.configured():
        raise PaymentProviderError("Платёжный провайдер не подключён")
    return await provider.create_payment(data)
