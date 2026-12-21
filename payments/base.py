"""Общий интерфейс платёжного провайдера."""

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

ProviderId = Literal["platega", "rollypay"]


@dataclass
class CreatePaymentInput:
    order_id: str
    amount: float
    payment_method: str
    plan_key: str
    user_id: int
    user_email: str
    username: str | None = None
    return_url: str = ""
    failed_url: str = ""
    description: str = ""


@dataclass
class CreatePaymentResult:
    payment_url: str
    payment_id: str
    provider: str


@dataclass
class WebhookCheckResult:
    ok: bool
    status: str = ""
    order_id: str | None = None
    payment_id: str | None = None
    amount: float | None = None
    raw: dict[str, Any] = field(default_factory=dict)


class PaymentProviderError(RuntimeError):
    def __init__(self, message: str, status: int | None = None, details: Any = None):
        super().__init__(message)
        self.status = status
        self.details = details


class PaymentProvider(Protocol):
    id: ProviderId
    title: str

    def configured(self) -> bool: ...

    def methods(self) -> list[str]: ...

    async def create_payment(self, data: CreatePaymentInput) -> CreatePaymentResult: ...

    def verify_webhook(self, headers: dict[str, str], raw_body: str) -> WebhookCheckResult: ...
