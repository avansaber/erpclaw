"""Online payment providers: their names and titles, their modules, and their hosts.

A provider is available when ``PROVIDER_MODULES`` holds its ``<name>_links`` and
``<name>_reads`` modules, so a later provider adds its two files and one line
there. A links module has ``create(ctx, row)``,
``switch_off(ctx, provider_link_id)`` and, when it can list its links,
``find_links(ctx)``; it may have ``CARD_WORDS``, a line for the pay link card,
and ``check_amount(amount, currency)``, which refuses an amount the provider
cannot take.
"""
from __future__ import annotations

from erpclaw_core.common import Ctx, Refusal

from . import paypal_links, paypal_reads, stripe_links, stripe_reads
from .settings import PROVIDER_WORDS, PROVIDERS, setting

__all__ = ["PROVIDERS", "PROVIDER_MODULES", "available", "host", "links_module", "reads_module",
           "switch_off_confirmed", "title"]

# Each provider that is here: its links module and its reads module.
PROVIDER_MODULES = {"stripe": (stripe_links, stripe_reads), "paypal": (paypal_links, paypal_reads)}

_STRIPE_HOST = "api.stripe.com"
_PAYPAL_LIVE = "api-m.paypal.com"
_PAYPAL_SANDBOX = "api-m.sandbox.paypal.com"


def title(provider: str) -> str:
    """The provider's name as the person reads it: Stripe, PayPal."""
    return PROVIDER_WORDS.get(provider, provider)


def _known(provider: str) -> str:
    if provider not in PROVIDERS:
        raise ValueError(f"unknown provider {provider!r}: say stripe or paypal")
    return provider


def _modules(provider: str) -> tuple:
    if not available(provider):
        raise ValueError(f"provider {provider!r} has no modules in this package")
    return PROVIDER_MODULES[provider]


def available(provider: str) -> bool:
    """Whether this package holds the provider's modules."""
    return _known(provider) in PROVIDER_MODULES


def links_module(provider: str):
    """The provider's links module."""
    return _modules(provider)[0]


def reads_module(provider: str):
    """The provider's reads module."""
    return _modules(provider)[1]


def host(ctx: Ctx, provider: str) -> str:
    """The host a provider's calls go to: PayPal's test host when its setting says so, else its live one;
    Stripe has one host. Without a setting, the live host."""
    if provider == "stripe":
        return _STRIPE_HOST
    if provider != "paypal":
        raise ValueError(f"unknown provider {provider!r}: say stripe or paypal")
    try:
        row = setting(ctx, provider)
    except Refusal as exc:
        if exc.code != "payments_not_set_up":
            raise
        return _PAYPAL_LIVE
    return _PAYPAL_SANDBOX if row["sandbox"] else _PAYPAL_LIVE


def switch_off_confirmed(status: int) -> bool:
    """Whether a provider's answer to a switch-off confirms the link is off: a 2xx, or a 404 (no such link)."""
    return 200 <= status <= 299 or status == 404
