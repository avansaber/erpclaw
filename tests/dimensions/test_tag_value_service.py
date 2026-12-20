"""A caller app names tags on its own card in the demo books."""
import json

import pytest
from lxml import html
from sqlalchemy import select

from erpclaw_books_server.views.card import card_page
from erpclaw_core import door, models as m
from erpclaw_core.common import Refusal, company_ctx, new_id, now
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.outcomes import committed_result
from erpclaw_core.plugins import Plugin, call_service
from service_plugins import install, manifest
from conftest import empty_books



class Tag(Input):
    kind: str
    name: str
    code: str | None = None
    make_kind: bool = False
    refuse: bool = False

    def takes_no_date(self, ctx):
        return True


def tag_preview(ctx, inp):
    return call_service(ctx, "caller", "core.preview_dimension_value", inp.model_dump(exclude={"refuse"}))


def preview(ctx, inp):
    out = tag_preview(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Name a tag")
    for row in out["card_rows"]:
        sh.line(row["label"], row["value"])
    return Preview(sh.card(), state_token(out["kind_id"], inp.name, inp.code))


def commit(ctx, inp, key):
    out = call_service(ctx, "caller", "core.make_dimension_value", inp.model_dump(exclude={"refuse"}))
    if inp.refuse:
        raise Refusal("The caller declined the record.", "record_declined")
    return Result("Named the tag.", out)


@pytest.fixture
def books(engine, monkeypatch):
    contract = WriteContract("caller_name_tag", "caller", "write", "Name a tag.", Tag,
                             preview=preview, commit=commit, find_by_operation_key=committed_result,
                             read_set=lambda ctx, inp: [tuple(row) for row in tag_preview(ctx, inp)["read_set"]],
                             moves_money=False, policy_class="ask", no_date_reason={"en": "Naming posts nothing."})
    app = Plugin(manifest=manifest("caller", contracts={contract.name: "write"},
                                   uses=["core.preview_dimension_value?", "core.make_dimension_value?"]),
                 kind="business-module", contracts=[contract], artifact_digest="0" * 64)
    install(monkeypatch, engine, app)
    return engine


def act(engine, action, **fields):
    return door.act(engine, action, fields, door.person(engine))


def approve(engine, card):
    assert card["kind"] == "card", card
    return door.approve(engine, card["card_id"], card["digest"], door.person(engine))


def posted(engine, action, **fields):
    out = approve(engine, act(engine, action, **fields))
    assert out["kind"] == "posted", out
    return out


def refused(out, code, words):
    assert (out["kind"], out.get("code"), out["text"]) == ("refusal", code, words)


def tag_state(conn):
    return [conn.execute(select(table).order_by(table.c.id)).all()
            for table in (m.dimension_type, m.dimension_value, m.audit_log, m.posting)]


def audit_details(engine, action, document_id):
    with engine.connect() as conn:
        return [json.loads(d) for d in conn.scalars(select(m.audit_log.c.detail).where(
            m.audit_log.c.action == action, m.audit_log.c.document_id == document_id))]


def bound_rows(engine, card):
    with engine.connect() as conn:
        raw = conn.scalar(select(m.approval.c.read_set_json).where(m.approval.c.id == card["card_id"]))
    return [(table, key) for table, key, digest in json.loads(raw)]


def rows(card):
    return [(r["label"], r["value"]) for r in card["rows"]]


def rendered_rows(card):
    page = html.fromstring(card_page(card, "", None))
    return [(row.xpath("normalize-space(td[1])"), row.xpath("normalize-space(td[2])"))
            for row in page.xpath("//div[@class='rows']/table//tr")]


def test_a_caller_card_makes_a_value_in_its_commit(books):
    """1. The approved card binds its inputs, names the value once and posts nothing."""
    posted(books, "add_dimension_kind", name="Department")
    posted(books, "set_policy_limit", amount="500.00")
    with books.connect() as conn:
        cid = company_ctx(conn).company_id
        kind_id = conn.scalar(select(m.dimension_type.c.id).where(m.dimension_type.c.name == "Department"))
        postings = conn.scalars(select(m.posting.c.id)).all()
    card = act(books, "caller_name_tag", kind="department", name="Harbor", code="H.1")
    assert card["kind"] == "card", card
    assert bound_rows(books, card) == [("company", cid), ("dimension_type", kind_id)]
    assert rows(card)[1:] == [("Existing kind", "Department"), ("Value", "Harbor"), ("Code", "H.1")]
    out = approve(books, card)
    assert out["kind"] == "posted", out
    repeat = approve(books, card)
    assert (repeat["kind"], repeat["text"], repeat["data"]) == ("posted", out["text"], out["data"])
    data = out["data"]
    assert data["kind_id"] == kind_id and data["kind_made"] is False
    assert audit_details(books, "add_dimension_value", data["value_id"]) == [
        {"kind": "Department", "name": "Harbor", "code": "H.1", "caller": "caller"}]
    listed = act(books, "list_dimensions", kind="Department")
    assert listed["data"]["kinds"][0]["values"] == [{"name": "Harbor", "frozen": False, "code": "H.1"}]
    with books.connect() as conn:
        assert conn.scalars(select(m.dimension_value.c.id).where(
            m.dimension_value.c.type_id == kind_id)).all() == [data["value_id"]]
        assert set(conn.scalars(select(m.posting.c.id))) == set(postings)


@pytest.mark.parametrize("literal_kind", ["Project (new)", "Project\t(new)"], ids=["space", "tab"])
def test_the_kind_is_made_when_asked(books, literal_kind):
    """2. A new kind is visible on the card before either row exists."""
    posted(books, "add_dimension_kind", name="Projects")
    posted(books, "add_dimension_kind", name=literal_kind)
    with books.connect() as conn:
        cid, before = company_ctx(conn).company_id, tag_state(conn)
    fields = {"kind": "Project", "name": "Harbor", "code": "HB"}
    refused(act(books, "caller_name_tag", **fields), "dimension_kind_unknown",
            "I can't find a tag kind called 'Project'.")
    card = act(books, "caller_name_tag", **fields, make_kind=True)
    assert card["kind"] == "card", card
    expected = [("Kind", "Project (new)"), ("Value", "Harbor"), ("Code", "HB")]
    assert rows(card)[1:] == expected
    existing = act(books, "caller_name_tag", **{**fields, "kind": "Project New"}, make_kind=True)
    assert existing["kind"] == "card", existing
    assert rendered_rows(card)[1:] == expected
    assert rendered_rows(existing)[1:] == [("Existing kind", "Project (new)"), *expected[1:]]
    assert rows(existing)[1:] == [("Existing kind", literal_kind), *expected[1:]]
    assert bound_rows(books, card) == [("company", cid)]
    with books.connect() as conn:
        assert tag_state(conn) == before
    out = approve(books, card)
    assert out["kind"] == "posted", out
    with books.connect() as conn:
        kid = conn.scalar(select(m.dimension_type.c.id).where(m.dimension_type.c.name == "Project"))
        vid = conn.execute(select(m.dimension_value.c.id).where(m.dimension_value.c.type_id == kid)).scalar_one()
    assert out["data"] == {**fields, "kind_id": kid, "value_id": vid, "kind_made": True,
                           "read_set": [["company", cid]],
                           "card_rows": [{"label": k, "value": v} for k, v in expected]}
    assert audit_details(books, "add_dimension_kind", kid) == [{"name": "Project", "code": None, "caller": "caller"}]
    assert audit_details(books, "add_dimension_value", vid) == [{**fields, "caller": "caller"}]
    reused = approve(books, existing)
    assert reused["kind"] == "posted", reused
    assert reused["data"]["kind"] == literal_kind and reused["data"]["kind_made"] is False


def test_the_tool_checks_hold_in_the_service(books):
    """3. Stored names resolve first and even frozen values keep their names and codes."""
    posted(books, "add_dimension_kind", name="Department")
    posted(books, "add_dimension_value", kind="Department", name="Harbor", code="HB")
    posted(books, "freeze_dimension_value", kind="Department", value="Harbor")
    # Older books can hold two distinct raw names with the same normalised spelling.
    with books.begin() as conn:
        conn.execute(m.dimension_type.insert().values(id=new_id(), company_id=company_ctx(conn).company_id,
                                                      name="Depart.ment", created_at=now()))
        before = tag_state(conn)
    for name in ("Harbor", "harbor"):
        refused(act(books, "caller_name_tag", kind="Department", name=name, code="!"),
                "dimension_value_exists", f"There is already a 'Department' tag called '{name}'.")
    refused(act(books, "caller_name_tag", kind="Department", name="Hill", code="HB"),
            "code_used", "HB is already used in Department.")
    for kind in ("Department", "Asset"):
        refused(act(books, "caller_name_tag", kind=kind, name="Hill", code="!HB", make_kind=True),
                "code_bad_shape", "A code holds letters, digits, dots and dashes, and starts with a letter or digit.")
    for make in (False, True):
        refused(act(books, "caller_name_tag", kind="department", name="Hill", make_kind=make),
                "dimension_kind_ambiguous", "More than one tag kind matches 'department': Depart.ment, Department. Which one?")
    with books.connect() as conn:
        assert tag_state(conn) == before


def test_the_tool_is_unchanged(engine):
    """4. Existing cards keep their rows, words and audit details with or without a code."""
    for kind, code in (("Department", None), ("Project", "PR")):
        suffix = f" (code {code})." if code else "."
        code_row = [("Code", code)] if code else []
        for action, fields, title, expected, words, detail, table in (
            ("add_dimension_kind", {"name": kind}, "Name a tag kind",
             [("Kind", kind), *code_row, ("Next", "Name its values next with add_dimension_value.")],
             f"Named the tag kind {kind}{suffix}", {"name": kind, "code": code}, m.dimension_type),
            ("add_dimension_value", {"kind": kind, "name": "Harbor"}, "Name a tag value",
             [("Kind", kind), ("Value", "Harbor"), *code_row], f"Named the {kind} tag Harbor{suffix}",
             {"kind": kind, "name": "Harbor", "code": code}, m.dimension_value),
        ):
            card = act(engine, action, **fields, code=code)
            assert card["kind"] == "card", card
            assert card["title"] == title and rows(card) == [("Company", "Stark Manufacturing"), *expected]
            assert card["books"] == [{"text": "Nothing is posted.", "amount": None}]
            out = approve(engine, card)
            assert (out["kind"], out["text"], out["data"]) == ("posted", words, detail)
            with engine.connect() as conn:
                doc_id = conn.execute(select(table.c.id).where(
                    table.c.name == fields["name"], table.c.code == code)).scalar_one()
            assert audit_details(engine, action, doc_id) == [detail]
        refused(act(engine, "add_dimension_kind", name=kind), "dimension_kind_exists",
                f"There is already a tag kind called '{kind}'.")
        refused(act(engine, "add_dimension_value", kind=kind, name="Harbor"), "dimension_value_exists",
                f"There is already a '{kind}' tag called 'Harbor'.")


def test_outside_an_approved_commit_it_refuses(books):
    """5. A direct preview has no side effects and a write needs the approved commit."""
    with books.begin() as conn:
        ctx = company_ctx(conn)
        before = tag_state(conn)
        args = {"kind": "Asset", "name": "Press", "code": "   ", "make_kind": True}
        out = call_service(ctx, "caller", "core.preview_dimension_value", args)
        assert out == {"kind": "Asset", "kind_id": None, "kind_made": True, "value_id": None,
                       "name": "Press", "code": None, "read_set": [["company", ctx.company_id]],
                       "card_rows": [{"label": "Kind", "value": "Asset (new)"}, {"label": "Value", "value": "Press"}]}
        with pytest.raises(Refusal) as caught:
            call_service(ctx, "caller", "core.make_dimension_value", args)
        assert caught.value.code == "service_outside_commit"
        for invalid in ({"kind": ""}, {"name": ""}, {"kind": "K" * 41}, {"name": "V" * 41},
                        {"code": "A" * 11}, {"kind": "Pro\x00ject"}, {"name": "Har\x00bor"}):
            fields = {**args, **invalid}
            with pytest.raises(Refusal) as caught:
                call_service(ctx, "caller", "core.preview_dimension_value", fields)
            assert caught.value.code == "service_input"
            answer = act(books, "caller_name_tag", **fields)
            assert (answer["kind"], answer.get("code")) == ("refusal", "service_input")
        assert tag_state(conn) == before


def test_a_refused_caller_card_leaves_no_value(books):
    """6. Refusal after the write rolls back both tag rows and both audits."""
    with books.connect() as conn:
        before = tag_state(conn)
    card = act(books, "caller_name_tag", kind="Asset", name="Press", make_kind=True, refuse=True)
    refused(approve(books, card), "record_declined", "Nothing was saved: The caller declined the record.")
    with books.connect() as conn:
        assert tag_state(conn) == before
