"""Payment providers. Only a mock gateway exists - the interface is what a real one must implement.

A real provider (JazzCash, Easypaisa, Stripe, ...) would:
  * create_checkout(intent) -> URL to send the user to
  * confirm(intent, payload) -> (ok, message), normally called from the provider's webhook
"""
from __future__ import annotations

from typing import Protocol

from .models import PaymentIntent


class PaymentProvider(Protocol):
    name: str

    def create_checkout(self, intent: PaymentIntent) -> str: ...

    def confirm(self, intent: PaymentIntent, payload: dict) -> tuple[bool, str]: ...


class MockProvider:
    """Fake gateway for demos. Card ending 0002 is declined, anything else succeeds."""

    name = "mock"

    def create_checkout(self, intent: PaymentIntent) -> str:
        return f"/pay/{intent.id}"

    def confirm(self, intent: PaymentIntent, payload: dict) -> tuple[bool, str]:
        card = "".join(ch for ch in str(payload.get("card", "")) if ch.isdigit())
        if len(card) < 12:
            return False, "Enter a card number (demo: any 16 digits, 4000 0000 0000 0002 is declined)"
        if card.endswith("0002"):
            return False, "Card declined (mock gateway)"
        return True, "Payment approved (mock gateway)"


PROVIDERS: dict[str, PaymentProvider] = {"mock": MockProvider()}
