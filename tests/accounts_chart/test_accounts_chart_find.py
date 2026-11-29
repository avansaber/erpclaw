"""find_account says 'an account', and still finds 6000."""
from __future__ import annotations

import pytest

from erpclaw_core import accounts
from erpclaw_core.common import Refusal, company_ctx


def test_find_account_unknown_sentence_and_known_number(engine):
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        with pytest.raises(Refusal) as caught:
            accounts.find_account(ctx, "Zzz")
        assert caught.value.code == "account_unknown"
        assert caught.value.message == "I can't find an account called 'Zzz'."
        assert caught.value.data["field"] == "account"
        assert caught.value.options
        assert accounts.find_account(ctx, "6000")["number"] == "6000"
