"""The credential check on key shapes and field names. Pure checks, no books.

Every sample here is made up in the shape of a real key; none is a real one.
"""
from __future__ import annotations

import secrets
import string

from erpclaw_core import credentials

STRIPE = "a1B2" * 6
GOOGLE = "AIza" + "xK9_-" * 7
AZURE = "AccountKey=" + "aB3+" * 21 + "=="


def test_stripe_style_keys_are_refused():
    assert credentials.check(f"sk_live_{STRIPE}") == "stripe_secret_key"
    assert credentials.check(f"sk_test_{STRIPE}") == "stripe_secret_key"
    assert credentials.check(f"rk_live_{STRIPE}") == "stripe_restricted_key"
    assert credentials.check(f"whsec_{STRIPE}") == "stripe_webhook_secret"


def test_a_webhook_secret_of_16_characters_is_refused():
    sample = "whsec_" + "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(16))
    assert credentials.check(sample) == "stripe_webhook_secret"
    assert credentials.check_typed(sample) == "stripe_webhook_secret"
    assert credentials.check(sample[:-1]) is None


def test_google_style_key_is_refused():
    assert credentials.check(GOOGLE) == "google_api_key"


def test_azure_account_key_is_refused():
    assert credentials.check(AZURE) == "azure_account_key"


def test_camel_case_credential_fields_are_refused():
    assert credentials.check({"apiToken": "zzzqqq111"}) == "password_assignment"
    assert credentials.check({"secretAccessKey": "zzzqqq111"}) == "password_assignment"
    assert credentials.check('{"apiToken": "zzzqqq111"}') == "password_assignment"
    assert credentials.check("apiToken: zzzqqq111") == "password_assignment"


def test_scrub_masks_the_new_shapes():
    masked = credentials.scrub(f"the key is sk_live_{STRIPE} today")
    assert masked.startswith("stripe_secret_key ")
    assert STRIPE not in masked
    masked = credentials.scrub(GOOGLE)
    assert masked.startswith("google_api_key ")
    assert GOOGLE not in masked


def test_ordinary_words_still_pass():
    assert credentials.check("the bearer of this invoice") is None
    assert credentials.check("my password is mine to keep") is None
    assert credentials.check({"token_count": 3}) is None
    assert credentials.check("a token of thanks") is None
