"""The loader refuses a due-work or poll declaration that names what the plugin does not own or keep.

Each refusal below plants a plugin whose manifest breaks one rule and fills the registry with it, as the
loader would.
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import service_plugins as sp  # noqa: E402
import due_work_standin as standin  # noqa: E402
from erpclaw_core.contracts import Contract, Input, Result, Service, ServiceModel  # noqa: E402
from erpclaw_core.declarations import DueBatch, DueWork, Poll  # noqa: E402
from erpclaw_core.manifest import Capabilities, ServiceDecl  # noqa: E402
from erpclaw_core.plugins import Plugin, PluginRefused, REGISTRY, Registry  # noqa: E402

PROBE = "loadprobe"


class DateIn(ServiceModel):
    date: dt.date | None = None


class ShapeOut(ServiceModel):
    count: int
    summary: str


def _service(name="tally", effect="read", inp=DateIn, out=ShapeOut):
    return Service(name, effect, inp, out, lambda ctx, i: {"count": 0, "summary": "none"})


class EmptyIn(Input):
    pass


def _read(name):
    return Contract(name, PROBE, "read", f"Read {name}.", EmptyIn,
                    run=lambda ctx, inp: Result("done", {}), amounts=())


def _write(name):
    return Contract(name, PROBE, "write", f"Write {name}.", EmptyIn,
                    preview=lambda ctx, inp: None, commit=lambda ctx, inp, key: None,
                    find_by_operation_key=lambda ctx, key: None,
                    read_set=lambda ctx, inp: [])


def _plug(services=(), contracts=(), kind="business-module", network=(), owned=(), **declare):
    return Plugin(
        manifest=sp.manifest(
            PROBE, contracts={c.name: c.effect for c in contracts},
            services=[ServiceDecl(name=s.name, effect=s.effect) for s in services],
            capabilities=Capabilities(network=list(network), files=[]), owned_tables=list(owned), **declare),
        kind=kind, contracts=list(contracts), services=list(services), artifact_digest="0" * 64)


def _refused(plugin) -> str:
    with pytest.raises(PluginRefused) as got:
        Registry().fill([REGISTRY.plugins[n] for n in REGISTRY.order] + [plugin])
    return str(got.value)


def _accepted(plugin) -> None:
    Registry().fill([REGISTRY.plugins[n] for n in REGISTRY.order] + [plugin])


# --- the shape checks accept what the stand-ins declare -----------------------------------------

def test_valid_declarations_load():
    _accepted(_plug(services=[_service()], contracts=[_read("gate"), _write("batch")],
                    due_work=[DueWork(service="tally",
                                       batches=[DueBatch(action="batch", gate="gate")])]))
    _accepted(_plug(services=[_service()], contracts=[_read("gate")],
                    due_work=[DueWork(service="tally", batches=[])]))


# --- the due-work declaration ---------------------------------------------------------------------

def test_unknown_service_is_refused():
    message = _refused(_plug(services=[_service()], due_work=[DueWork(service="missing", batches=[])]))
    assert "due work for service missing, which is not one of its read services" in message


def test_write_service_is_refused():
    message = _refused(_plug(services=[_service("tally", "write")],
                             due_work=[DueWork(service="tally", batches=[])]))
    assert "due work for service tally, which is not one of its read services" in message


class NoDateIn(ServiceModel):
    pass


class ExtraIn(ServiceModel):
    date: dt.date | None = None
    other: str = ""


class TextDateIn(ServiceModel):
    date: str = ""


@pytest.mark.parametrize("inp", [NoDateIn, ExtraIn, TextDateIn])
def test_input_without_a_date_alone_is_refused(inp):
    message = _refused(_plug(services=[_service(inp=inp)], due_work=[DueWork(service="tally", batches=[])]))
    assert "due-work service tally does not take a date alone" in message


class NoCountOut(ServiceModel):
    summary: str


class NoSummaryOut(ServiceModel):
    count: int


class TextCountOut(ServiceModel):
    count: str
    summary: str


class IntSummaryOut(ServiceModel):
    count: int
    summary: int


@pytest.mark.parametrize("out", [NoCountOut, NoSummaryOut, TextCountOut, IntSummaryOut])
def test_output_without_count_and_summary_is_refused(out):
    message = _refused(_plug(services=[_service(out=out)], due_work=[DueWork(service="tally", batches=[])]))
    assert "due-work service tally answers no count and summary" in message


def test_unknown_batch_action_is_refused():
    message = _refused(_plug(services=[_service()], contracts=[_read("gate")],
                             due_work=[DueWork(service="tally",
                                                batches=[DueBatch(action="batch", gate="gate")])]))
    assert "due-work batch action batch is not one of its write contracts" in message


def test_read_batch_action_is_refused():
    message = _refused(_plug(services=[_service()], contracts=[_read("batch"), _read("gate")],
                             due_work=[DueWork(service="tally",
                                                batches=[DueBatch(action="batch", gate="gate")])]))
    assert "due-work batch action batch is not one of its write contracts" in message


def test_unknown_gate_is_refused():
    message = _refused(_plug(services=[_service()], contracts=[_write("batch")],
                             due_work=[DueWork(service="tally",
                                                batches=[DueBatch(action="batch", gate="gate")])]))
    assert "due-work gate gate is not one of its read contracts" in message


def test_write_gate_is_refused():
    message = _refused(_plug(services=[_service()], contracts=[_write("batch"), _write("gate")],
                             due_work=[DueWork(service="tally",
                                                batches=[DueBatch(action="batch", gate="gate")])]))
    assert "due-work gate gate is not one of its read contracts" in message


def test_service_declared_twice_is_refused():
    message = _refused(_plug(services=[_service()],
                             due_work=[DueWork(service="tally", batches=[]),
                                       DueWork(service="tally", batches=[])]))
    assert "declares due work for service tally twice" in message


# --- the poll -------------------------------------------------------------------------------------

def test_poll_on_a_business_module_is_refused():
    message = _refused(_plug(contracts=[_read("fetch")], network=["poll.example"], owned=["probe_state"],
                             state_tables=["probe_state"], poll=Poll(read="fetch", calls=20, seconds=60)))
    assert "declares a poll or state tables, but it is not a connector" in message


def test_state_tables_on_a_business_module_are_refused():
    message = _refused(_plug(network=["poll.example"], owned=["probe_state"],
                             state_tables=["probe_state"]))
    assert "declares a poll or state tables, but it is not a connector" in message


def test_poll_without_a_network_host_is_refused():
    message = _refused(_plug(contracts=[_read("fetch")], kind="connector", owned=["probe_state"],
                             state_tables=["probe_state"], poll=Poll(read="fetch", calls=20, seconds=60)))
    assert "declares a poll or state tables, but it names no network host" in message


def test_poll_without_a_state_table_is_refused():
    message = _refused(_plug(contracts=[_read("fetch")], kind="connector", network=["poll.example"],
                             poll=Poll(read="fetch", calls=20, seconds=60)))
    assert "declares a poll with no state table" in message


def test_state_table_outside_owned_tables_is_refused():
    message = _refused(_plug(contracts=[_read("fetch")], kind="connector", network=["poll.example"],
                             owned=["probe_state"], state_tables=["other_state"],
                             poll=Poll(read="fetch", calls=20, seconds=60)))
    assert "state table other_state is not one of its owned tables" in message


def test_unknown_poll_read_is_refused():
    message = _refused(_plug(kind="connector", network=["poll.example"], owned=["probe_state"],
                             state_tables=["probe_state"], poll=Poll(read="fetch", calls=20, seconds=60)))
    assert "poll read fetch is not one of its read contracts" in message


def test_write_poll_read_is_refused():
    message = _refused(_plug(contracts=[_write("fetch")], kind="connector", network=["poll.example"],
                             owned=["probe_state"], state_tables=["probe_state"],
                             poll=Poll(read="fetch", calls=20, seconds=60)))
    assert "poll read fetch is not one of its read contracts" in message


class RequiredIn(Input):
    name: str


def test_poll_read_needing_input_is_refused():
    read = Contract("fetch", PROBE, "read", "Read fetch.", RequiredIn,
                    run=lambda ctx, inp: Result("done", {}), amounts=())
    message = _refused(_plug(contracts=[read], kind="connector", network=["poll.example"],
                             owned=["probe_state"], state_tables=["probe_state"],
                             poll=Poll(read="fetch", calls=20, seconds=60)))
    assert "poll read fetch takes more than an empty call" in message


@pytest.mark.parametrize("calls,seconds", [(0, 60), (101, 60), (20, 0), (20, 301)])
def test_poll_budget_outside_its_range_is_refused(calls, seconds):
    with pytest.raises(ValidationError):
        Poll(read="fetch", calls=calls, seconds=seconds)


def test_declaration_names_outside_their_shape_are_refused():
    with pytest.raises(ValidationError):
        DueWork(service="Bad-Name", batches=[])
    with pytest.raises(ValidationError):
        DueBatch(action="make things", gate="gate")
    with pytest.raises(ValidationError):
        Poll(read="fetch things", calls=20, seconds=60)


def test_connector_declarations_match_the_standin_shape():
    assert standin.FETCHPROBE_DUE_WORK[0].service == "probe_tally"
    assert standin.fetchprobe_plugin(calls=2, seconds=60).manifest.poll.calls == 2
