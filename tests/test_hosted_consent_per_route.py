"""One live hosted-model consent per company and route."""
from sqlalchemy import select

from erpclaw_core import approvals, hosted_consent, models as m
from erpclaw_core.hosted_consent import consent_matches_route, live_consent, route_fields, route_for_request
from erpclaw_core.plugins import REGISTRY

ADDRESS = "models.example.test:443"
SONNET = ("anthropic", "claude-sonnet-4-5")
HAIKU = ("anthropic", "claude-haiku-4-5")


def approve_route(engine, provider, model_id):
    """Propose and approve the consent card for one route; return its route fields."""
    route = route_for_request(provider, model_id, endpoint=ADDRESS)
    card = approvals.propose(engine, REGISTRY.contracts["consent_hosted_model"], dict(route))
    assert card.status == "card", card
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out
    return route


def approve_fields(engine, fields):
    """Propose and approve the consent card for explicit route fields; return them."""
    card = approvals.propose(engine, REGISTRY.contracts["consent_hosted_model"], dict(fields))
    assert card.status == "card", card
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out
    return fields


def company_id(engine):
    with engine.connect() as conn:
        return conn.execute(select(m.company.c.id)).scalar_one()


def live_rows(engine):
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(m.hosted_books_consent).where(
            m.hosted_books_consent.c.company_id == company_id(engine),
            m.hosted_books_consent.c.status == "live")).mappings()]


def route_key(fields):
    return tuple(fields[name] for name in ("profile_name", "provider", "model_id", "endpoint_host"))


def test_two_routes_approve_and_both_stay_live(engine):
    """Mutation: keep the live index on the company alone, so the second approval fails."""
    sonnet = approve_route(engine, *SONNET)
    haiku = approve_route(engine, *HAIKU)
    assert route_key(sonnet) != route_key(haiku)
    rows = live_rows(engine)
    assert len(rows) == 2
    by_model = {row["model_id"]: row for row in rows}
    assert set(by_model) == {sonnet["model_id"], haiku["model_id"]}
    assert consent_matches_route(by_model[sonnet["model_id"]], sonnet)
    assert consent_matches_route(by_model[haiku["model_id"]], haiku)


def test_withdraw_one_route_leaves_the_other_live(engine):
    """Mutation: withdraw every live row of the company instead of the one route."""
    sonnet = approve_route(engine, *SONNET)
    haiku = approve_route(engine, *HAIKU)
    with engine.begin() as conn:
        conn.execute(m.hosted_books_consent.update().where(
            m.hosted_books_consent.c.company_id == company_id(engine),
            m.hosted_books_consent.c.model_id == sonnet["model_id"]).values(status="withdrawn"))
    rows = live_rows(engine)
    assert [row["model_id"] for row in rows] == [haiku["model_id"]]
    assert consent_matches_route(rows[0], haiku)


def test_same_route_again_withdraws_the_old_row_and_keeps_the_other_route(engine):
    """Mutation: insert without withdrawing (the old row stays live) or withdraw every route."""
    sonnet = approve_route(engine, *SONNET)
    haiku = approve_route(engine, *HAIKU)
    renewed = approve_route(engine, *SONNET)
    assert renewed["route_digest"] == sonnet["route_digest"]
    with engine.connect() as conn:
        sonnet_rows = list(conn.execute(select(m.hosted_books_consent).where(
            m.hosted_books_consent.c.company_id == company_id(engine),
            m.hosted_books_consent.c.model_id == sonnet["model_id"])).mappings())
    assert sorted(row["status"] for row in sonnet_rows) == ["live", "withdrawn"]
    assert len({row["operation_key"] for row in sonnet_rows}) == 2
    assert len({row["approval_id"] for row in sonnet_rows}) == 2
    rows = live_rows(engine)
    assert len(rows) == 2
    by_model = {row["model_id"]: row for row in rows}
    assert consent_matches_route(by_model[sonnet["model_id"]], sonnet)
    assert consent_matches_route(by_model[haiku["model_id"]], haiku)


def test_version_2_approval_of_the_same_route_withdraws_version_1(engine, monkeypatch):
    """Mutation: index or withdraw by the digest, so the version-1 row stays live beside version 2."""
    v1 = route_fields("hosted", "anthropic", "claude-sonnet-4-5", ADDRESS, wording_version="1")
    with monkeypatch.context() as patch:  # given while version 1 was the words of the books
        patch.setattr(hosted_consent, "WORDING_VERSION", "1")
        approve_fields(engine, v1)
    rows = live_rows(engine)
    assert len(rows) == 1 and rows[0]["wording_version"] == "1"
    v2 = approve_route(engine, *SONNET)
    assert route_key(v2) == route_key(v1)
    assert v2["route_digest"] != v1["route_digest"]
    rows = live_rows(engine)
    assert len(rows) == 1
    assert rows[0]["wording_version"] == v2["wording_version"]
    assert rows[0]["route_digest"] == v2["route_digest"]
    with engine.connect() as conn:
        all_rows = list(conn.execute(select(m.hosted_books_consent).where(
            m.hosted_books_consent.c.company_id == company_id(engine))).mappings())
    assert sorted(row["status"] for row in all_rows) == ["live", "withdrawn"]
    assert {row["wording_version"] for row in all_rows} == {"1", v2["wording_version"]}


def test_live_consent_returns_each_route(engine):
    """Mutation: live_consent reads one row by company, failing as soon as two routes are live."""
    sonnet = approve_route(engine, *SONNET)
    haiku = approve_route(engine, *HAIKU)
    cid = company_id(engine)
    with engine.connect() as conn:
        found_sonnet = live_consent(conn, cid, sonnet)
        found_haiku = live_consent(conn, cid, haiku)
        assert found_sonnet is not None and found_sonnet["model_id"] == sonnet["model_id"]
        assert found_haiku is not None and found_haiku["model_id"] == haiku["model_id"]
        assert found_sonnet["route_digest"] == sonnet["route_digest"]
        assert found_haiku["route_digest"] == haiku["route_digest"]
        assert consent_matches_route(found_sonnet, sonnet)
        assert consent_matches_route(found_haiku, haiku)
        assert not consent_matches_route(found_sonnet, haiku)
        assert not consent_matches_route(found_haiku, sonnet)
