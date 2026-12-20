"""Every write names the most it may be under the owner's posting limit, and the batches and provider results
always ask. Limit 500.00 USD where one is set."""
from __future__ import annotations

import pytest

from erpclaw_core import door
from erpclaw_core.contracts import POLICY_CLASSES, Contract, WriteContract
from erpclaw_core.plugins import REGISTRY, PluginRefused, load_plugins
from test_policy_posts import PLANTED_REMOVAL, set_limit
from test_plugins import plug, refused


@pytest.fixture(autouse=True)
def _loaded():
    load_plugins()


def test_every_write_contract_names_its_policy_class():
    """Test 13, the guard: every WriteContract the registry holds names one of the five classes explicitly; none,
    the default, would be read as ask, and is refused here. The fixed ones keep their class."""
    writes = {n: c for n, c in REGISTRY.contracts.items() if isinstance(c, WriteContract)}
    assert writes
    missing = sorted(n for n, c in writes.items() if c.policy_class is None)
    assert missing == [], f"writes with no policy_class: {missing}"
    unknown = sorted(n for n, c in writes.items() if c.policy_class not in POLICY_CLASSES)
    assert unknown == []
    plain = sorted(n for n, c in REGISTRY.contracts.items()
                   if c.effect != "read" and not isinstance(c, WriteContract))
    assert plain == [], f"writes built as a plain Contract, which are read as ask: {plain}"
    fixed = {"pay_supplier": "money_out", "reverse_supplier_payment": "money_out", "refund_customer": "money_out",
             "email_invoice": "mails", "delete_draft_bill": "deletion", "remove_attachment": "deletion",
             "cancel_invoice": "ask", "reverse_payment": "ask", "close_year": "ask", "record_opening_position": "ask",
             "make_due_invoices": "ask", "send_due_reminders": "ask", "post_provider_results": "ask",
             "consent_hosted_model": "ask", "set_policy_limit": "ask", "create_invoice": "routine",
             "add_customer": "routine"}
    assert {n: writes[n].policy_class for n in fixed} == fixed
    for name, contract in writes.items():
        if contract.effect == "destructive":
            assert contract.policy_class == "deletion", name


def test_an_unknown_policy_class_is_refused_at_load():
    """Test 14: a plugin whose write names a class outside the five is refused when it loads, in the load check's
    words; the same write with no class loads (none is read as ask)."""
    from dataclasses import replace

    odd = replace(PLANTED_REMOVAL, plugin="oddclass", policy_class="sometimes")
    words = refused(plug("oddclass", contracts=[odd]))
    assert words == ("app oddclass: write remove_planted declares policy_class 'sometimes', not one of ask, "
                     "routine, money_out, mails, deletion. Declare one of the five classes on its contract.")
    from test_plugins import fill

    fill(plug("oddclass", contracts=[replace(odd, policy_class=None)]))
    with pytest.raises(PluginRefused):
        fill(plug("oddclass", contracts=[replace(odd, policy_class="Routine")]))
    assert isinstance(PLANTED_REMOVAL, Contract)


@pytest.mark.parametrize("name", ["make_due_invoices", "post_provider_results"])
def test_batches_and_provider_results_ask(request, engine, name):
    """Test 15: the due-invoice batch and the provider results carry an explicit ask, so each returns a card from
    its own scenario even within a limit of 500.00."""
    from test_moves_money import _money_scenarios, _scenarios

    assert REGISTRY.contracts[name].policy_class == "ask"
    owner = door.person(engine)
    args, _words = (_money_scenarios().get(name) or _scenarios()[name])(request, engine)
    set_limit(engine, owner, "500.00")
    out = door.act(engine, name, args, owner)
    assert out["kind"] == "card", out
