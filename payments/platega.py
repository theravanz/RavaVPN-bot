"""Адаптер Platega. Логика перенесена из database.create_payment без изменений."""

from __future__ import annotations

import json
import logging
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

METHOD_IDS = {"sbp": 2, "card": 11, "crypto": 13}


def platega_api_url() -> str:
    """Актуальный URL Platega `POST /transaction/process`."""
    use_sandbox = settings.PLATEGA_USE_SANDBOX
    api_url = (settings.PLATEGA_SANDBOX_URL if use_sandbox else settings.PLATEGA_API_URL).strip()
    if not api_url:
        return ""
    # Старые .env могли хранить устаревший /api/v1/transactions.
    if "/api/v1/" in api_url:
        parts = urlsplit(api_url)
        api_url = urlunsplit((parts.scheme, parts.netloc, "/transaction/process", "", ""))
    elif not api_url.rstrip("/").endswith("/transaction/process"):
        api_url = api_url.rstrip("/") + "/transaction/process"
    return api_url


def is_placeholder(value: str) -> bool:
    import re

    return bool(re.match(r"^(your[_-]|change[_-]?me|secret[_-]?key$|test[_-]?key$|xxx)", value, re.I))


class PlategaProvider:
    id = "platega"
    title = "Platega"

    def configured(self) -> bool:
        return bool(
            settings.PLATEGA_MERCHANT_ID
            and settings.PLATEGA_SECRET_KEY
            and not is_placeholder(settings.PLATEGA_MERCHANT_ID)
            and not is_placeholder(settings.PLATEGA_SECRET_KEY)
        )

    def methods(self) -> list[str]:
        return list(METHOD_IDS)

    def api_url(self) -> str:
        return platega_api_url()

    async def create_payment(self, data: CreatePaymentInput) -> CreatePaymentResult:
        if not self.configured():
            raise PaymentProviderError("Платёжный провайдер не подключён")
        api_url = self.api_url()
        if not api_url:
            raise PaymentProviderError("PLATEGA_API_URL не задан")

        method_id = METHOD_IDS.get(data.payment_method, METHOD_IDS["sbp"])
        payload = {
            "paymentMethod": method_id,
            "paymentDetails": {
                "amount": round(float(data.amount), 2),
                "currency": "RUB",
            },
            "description": data.description or f"Подписка RAVACONNECT · {data.plan_key}",
            "return": data.return_url,
            "failedUrl": data.failed_url or data.return_url,
            "payload": data.order_id,
            "orderId": data.order_id,
            "metadata": {
                "user_email": data.user_email,
                "userId": str(data.user_id),
                **({"userName": data.username} if data.username else {}),
            },
        }
        headers = {
            "X-MerchantId": settings.PLATEGA_MERCHANT_ID,
            "X-Secret": settings.PLATEGA_SECRET_KEY,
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
                        payment_url = body.get("redirect") or body.get("url")
                        transaction_id = body.get("transactionId") or body.get("id")
                        if payment_url:
                            return CreatePaymentResult(
                                payment_url=payment_url,
                                payment_id=str(transaction_id or ""),
                                provider=self.id,
                            )
                    log.warning("Platega create failed: %s %s", resp.status, text)
                    raise PaymentProviderError(
                        f"Не удалось создать платёж в Platega ({resp.status})",
                        resp.status,
                        body,
                    )
        except PaymentProviderError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise PaymentProviderError(
                "Не удалось связаться с Platega", None, str(exc)
            ) from exc

    def verify_webhook(self, headers: dict[str, str], raw_body: str) -> WebhookCheckResult:
        lower = {k.lower(): v for k, v in headers.items()}
        ok = (
            lower.get("x-merchantid") == settings.PLATEGA_MERCHANT_ID
            and lower.get("x-secret") == settings.PLATEGA_SECRET_KEY
            and bool(settings.PLATEGA_SECRET_KEY)
        )
        try:
            body = json.loads(raw_body) if raw_body else {}
        except json.JSONDecodeError:
            body = {}
        amount = body.get("paymentDetails", {}).get("amount") if isinstance(body, dict) else None
        try:
            amount_val = float(amount) if amount is not None else None
        except (TypeError, ValueError):
            amount_val = None
        return WebhookCheckResult(
            ok=ok,
            status=str(body.get("status", "")),
            order_id=body.get("payload") or body.get("orderId") or body.get("order_id"),
            payment_id=body.get("id") or body.get("transactionId") or body.get("paymentId"),
            amount=amount_val,
            raw=body if isinstance(body, dict) else {},
        )
