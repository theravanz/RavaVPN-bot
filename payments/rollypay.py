"""Адаптер Rollypay (https://docs.rollypay.io).

Создание платежа: POST /api/v1/payments
Заголовки: X-API-Key (api_key кассы), X-Nonce (уникальный UUID).
Ответ: pay_url, payment_id.
Вебхуки: HMAC-SHA256 от `${X-Timestamp}.${raw_body}` с ключом signing_secret,
сравнение с заголовком X-Signature.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import uuid
from urllib.parse import urlsplit, urlunsplit

import aiohttp

from config import settings
from .base import (
    CreatePaymentInput,
    CreatePaymentResult,
    PaymentProviderError,
    WebhookCheckResult,
)

log = logging.getLogger(__name__)

DEFAULT_API_URL = "https://rollypay.io/api/v1/payments"


def is_placeholder(value: str) -> bool:
    return bool(re.match(r"^(your[_-]|change[_-]?me|secret[_-]?key$|test[_-]?key$|xxx)", value, re.I))


def resolve_api_url(raw: str | None) -> str:
    """Приводит настроенный URL к ручке POST /api/v1/payments. Пусто — не задан."""
    value = (raw or "").strip()
    if not value:
        return ""
    try:
        parts = urlsplit(value)
        path = parts.path.rstrip("/")
        if path.endswith("/api/v1/payments"):
            new_path = path
        elif path.endswith("/api/v1"):
            new_path = f"{path}/payments"
        elif not path:
            new_path = "/api/v1/payments"
        else:
            new_path = f"{path}/api/v1/payments"
        return urlunsplit((parts.scheme, parts.netloc, new_path, "", ""))
    except ValueError:
        return ""


class RollypayProvider:
    id = "rollypay"
    title = "Rollypay"

    def configured(self) -> bool:
        return bool(
            settings.ROLLYPAY_SECRET_KEY
            and settings.ROLLYPAY_WEBHOOK_SECRET
            and self.api_url()
            and not is_placeholder(settings.ROLLYPAY_SECRET_KEY)
            and not is_placeholder(settings.ROLLYPAY_WEBHOOK_SECRET)
        )

    def methods(self) -> list[str]:
        raw = settings.ROLLYPAY_METHODS or "sbp,card"
        return [item.strip().lower() for item in raw.split(",") if item.strip()]

    def api_url(self) -> str:
        return resolve_api_url(settings.ROLLYPAY_API_URL)

    async def create_payment(self, data: CreatePaymentInput) -> CreatePaymentResult:
        if not self.configured():
            raise PaymentProviderError("Платёжный провайдер не подключён")
        api_url = self.api_url()
        if not api_url:
            raise PaymentProviderError("ROLLYPAY_API_URL не задан")

        limit = float(settings.ROLLYPAY_MAX_TRANSACTION_RUB or 0)
        if limit > 0 and float(data.amount) > limit:
            raise PaymentProviderError(
                f"Сумма одной транзакции не может превышать {limit:.0f} ₽"
            )

        amount = f"{float(data.amount):.2f}"
        method = (data.payment_method or "").strip().lower()
        allowed = self.methods()
        if method not in allowed:
            method = allowed[0] if allowed else "sbp"

        payload: dict = {
            "amount": amount,
            "payment_currency": "RUB",
            "payment_method": method,
            "order_id": data.order_id,
            "description": data.description or f"Подписка RAVACONNECT · {data.plan_key}",
            "customer_id": str(data.user_id),
            "metadata": {
                "user_email": data.user_email,
                "userId": str(data.user_id),
                **({"userName": data.username} if data.username else {}),
                **({"plan_key": data.plan_key} if data.plan_key else {}),
            },
        }
        if data.return_url:
            payload["success_redirect_url"] = data.return_url
        if data.failed_url or data.return_url:
            payload["fail_redirect_url"] = data.failed_url or data.return_url
        if settings.ROLLYPAY_MERCHANT_ID:
            payload["terminal_id"] = settings.ROLLYPAY_MERCHANT_ID
        if settings.ROLLYPAY_USE_SANDBOX:
            payload["test"] = True

        headers = {
            "X-API-Key": settings.ROLLYPAY_SECRET_KEY,
            "X-Nonce": str(uuid.uuid4()),
            "Content-Type": "application/json",
        }

        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(api_url, json=payload, headers=headers) as resp:
                    text = await resp.text()
                    try:
                        body = json.loads(text) if text else {}
                    except json.JSONDecodeError:
                        body = {}
                    if resp.status == 200:
                        pay_url = body.get("pay_url") or ""
                        payment_id = body.get("payment_id") or ""
                        if pay_url:
                            return CreatePaymentResult(
                                payment_url=pay_url,
                                payment_id=str(payment_id),
                                provider=self.id,
                            )
                    log.warning("Rollypay create failed: %s %s", resp.status, text)
                    message = (
                        body.get("error")
                        or body.get("message")
                        or body.get("detail")
                        or f"Rollypay ответила {resp.status}"
                    )
                    if isinstance(message, dict):
                        message = message.get("message") or json.dumps(message, ensure_ascii=False)
                    raise PaymentProviderError(str(message), resp.status, body)
        except PaymentProviderError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise PaymentProviderError(
                "Не удалось связаться с Rollypay", None, str(exc)
            ) from exc

    def verify_webhook(self, headers: dict[str, str], raw_body: str) -> WebhookCheckResult:
        lower = {k.lower(): v for k, v in headers.items()}
        signature = lower.get("x-signature", "")
        timestamp = lower.get("x-timestamp", "")
        secret = settings.ROLLYPAY_WEBHOOK_SECRET

        ok = False
        if secret and signature and timestamp:
            expected = hmac.new(
                secret.encode(),
                f"{timestamp}.{raw_body}".encode(),
                hashlib.sha256,
            ).hexdigest()
            ok = hmac.compare_digest(expected, signature.strip().lower())

        try:
            body = json.loads(raw_body) if raw_body else {}
        except json.JSONDecodeError:
            body = {}
        amount = body.get("amount") if isinstance(body, dict) else None
        try:
            amount_val = float(amount) if amount is not None else None
        except (TypeError, ValueError):
            amount_val = None

        return WebhookCheckResult(
            ok=ok,
            status=str(body.get("status", "")) if isinstance(body, dict) else "",
            order_id=body.get("order_id") if isinstance(body, dict) else None,
            payment_id=body.get("payment_id") if isinstance(body, dict) else None,
            amount=amount_val,
            raw=body if isinstance(body, dict) else {},
        )
