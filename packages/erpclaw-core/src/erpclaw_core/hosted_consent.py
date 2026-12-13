"""Read hosted consent only when its granting evidence remains verifiable."""
from __future__ import annotations

import json

from sqlalchemy import inspect, select, text
from sqlalchemy.engine import Connection, RowMapping

from .ledger import _for_update
from .models import approval, hosted_books_consent, operation_outcome

TEXT = {
    "title": "Use a hosted model",
    "details": "Details",
    "unreviewed": "This route does not have reviewed consent wording.",
    "unknown_route": "The chat program did not name its model, so no consent can be given for it.",
    "invalid_host": "This route does not have a valid host.",
    "recorded": "Hosted model consent recorded.",
    "recipient": "Use a hosted model for the assistant.",
    "sharing": "What you type, and what the assistant reads from your books to answer you, will be sent to the model's provider.",
    "contributor_training": "The provider may use what is sent to improve its AI models.",
    "standard_training": "The provider says it does not use this to train its models",
    "third_party": "Your books include your customers' and suppliers' names and contact details. By continuing you confirm you may share them with the model's provider for this purpose.",
    "photo": "A photo you add to a message, such as a receipt, is sent to the model's provider too, each time only after you say so.",
    "guard": "Passwords and keys in the usual formats are blocked before sending; give a key only in the secure field, never in the chat.",
    "undo": "You can stop this at any time in setup. What was already sent can't be recalled.",
    "private": "If you decline, the assistant cannot use this model with your books.",
    "unknown_retention": "Retention is unknown to the engine.",
}


def live_consent(conn: Connection, company_id: str, route: dict) -> RowMapping | None:
    """Return a live row only if its committed approval and outcome still cover it."""
    from .approvals import _fields, digest

    if not inspect(conn).has_table(hosted_books_consent.name):
        return None
    row = conn.execute(select(hosted_books_consent).where(
        hosted_books_consent.c.company_id == company_id,
        hosted_books_consent.c.profile_name == route["profile_name"],
        hosted_books_consent.c.provider == route["provider"],
        hosted_books_consent.c.model_id == route["model_id"],
        hosted_books_consent.c.endpoint_host == route["endpoint_host"],
        hosted_books_consent.c.status == "live",
    )).mappings().one_or_none()
    if row is None:
        return None
    grant = conn.execute(select(approval).where(
        approval.c.id == row["approval_id"], approval.c.company_id == company_id,
        approval.c.operation_key == row["operation_key"], approval.c.contract == "consent_hosted_model",
        approval.c.status == "consumed",
    )).mappings().one_or_none()
    if grant is None:
        return None
    outcome = conn.execute(select(operation_outcome).where(
        operation_outcome.c.key == row["operation_key"], operation_outcome.c.company_id == company_id,
        operation_outcome.c.approval_id == row["approval_id"], operation_outcome.c.card_digest == grant["digest"],
        operation_outcome.c.status == "committed",
    )).first()
    if outcome is None:
        return None
    try:
        args, read_set, card = (json.loads(grant[name]) for name in ("args_json", "read_set_json", "card_json"))
        if digest(_fields(grant, args, read_set, card)) != grant["digest"]:
            return None
        if "contributor" in row["model_id"].lower():
            if TEXT["contributor_training"] not in card.get("books", []):
                return None
        for field in ("profile_name", "provider", "model_id", "endpoint_host", "route_digest", "route_version",
                      "retention_version", "wording_version"):
            if args.get(field) != row[field]:
                return None
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    return row


def commit_consent(conn: Connection, approval_id: str, company_id: str, route_digest: str) -> None:
    """Commit a grant only after verifying the stored card in this transaction."""
    from .approvals import _fields, digest

    grant = conn.execute(_for_update(conn, select(approval).where(
        approval.c.id == approval_id))).mappings().one()
    try:
        args, read_set, card = (json.loads(grant[name]) for name in ("args_json", "read_set_json", "card_json"))
        valid = digest(_fields(grant, args, read_set, card)) == grant["digest"]
    except (AttributeError, KeyError, TypeError, ValueError):
        valid = False
    if not valid:
        raise ValueError("Hosted consent approval evidence is invalid.")
    conn.execute(text("SELECT erpclaw_hosted_consent_commit(:approval_id, :company_id, :route_digest)"),
                 {"approval_id": approval_id, "company_id": company_id, "route_digest": route_digest})

#: The decided paragraph that leads every hosted route's consent card,
#: with the model and the provider filled in by code from the route.
PARAGRAPH = ("To answer you, {model} from {provider} reads the parts of your books that each question needs: "
             "names, amounts, dates and documents. {provider} is a separate company, and its own terms apply to "
             "that data. Nothing goes to {provider} until you approve. You can withdraw this consent at any time.")
#: The consent wording version every new route carries. Version 2 names the
#: model and its company by their display names; a consent given
#: under version 1 no longer matches, so the owner is asked again. Version 3
#: adds the photo sentence: a consent given under version 2 no longer
#: matches, so each person is asked once more.
WORDING_VERSION = "3"

#: Display names for the consent paragraph, keyed by the ids the route
#: carries (rule 6: never the owner's words). Providers map to their company
#: name; "passes_on" marks a provider that forwards the request to the
#: model's own provider. Models map to their display name. An id not listed
#: here is shown as sent; Muse's model ids are not listed and show as sent.
#: The display name of the company behind the Muse route, used by the
#: paragraph, is PROVIDERS["muse"]["name"]. The card's facts (TEXT) name no provider.
PROVIDERS = {
    "anthropic": {"name": "Anthropic"},
    "openrouter": {"name": "OpenRouter", "passes_on": True},
    "muse": {"name": "Meta"},
}
MODELS = {
    "claude-sonnet-5-5": "Claude Sonnet 5.5",
    "claude-haiku-5-5": "Claude Haiku 5.5",
    "qwen/qwen3.5-9b": "Qwen3.5 9B",
    "qwen/qwen3.5-27b": "Qwen3.5 27B",
}
#: The sentence added after the paragraph's second sentence for a provider
#: that passes the request on, with the provider's display name filled in.
PASSES_ON_SENTENCE = "{provider} passes the request on to the model's own provider."

# The paragraph covers every route, so no route needs reviewed words of its own. Reviewed facts of one
# profile, added here only after review and versioning, are shown below the paragraph, as Muse's facts are.
REVIEWED_WORDING: dict[tuple[str, str], dict[str, str]] = {}
REVIEWED_RETENTION: dict[tuple[str, str], str] = {}

# The paragraph, the third-party wording and all other profile wording require legal review before public
# release. The third-party wording applies to Muse; reviewed profile-specific wording applies only to its own route.
def route_fields(profile_name: str, provider: str, model_id: str, endpoint_host: str,
                 *, route_version: str = "1", retention_version: str = "1", wording_version: str = WORDING_VERSION) -> dict:
    import hashlib
    fields = dict(profile_name=profile_name, provider=provider, model_id=model_id, endpoint_host=endpoint_host,
                  route_version=route_version, retention_version=retention_version, wording_version=wording_version)
    fields["route_digest"] = hashlib.sha256(json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return fields


def paragraph(fields: dict) -> str:
    """The decided paragraph for one route: its model and the company that provides it."""
    provider_id = fields["provider"]
    entry = PROVIDERS.get(provider_id) or {}
    provider = entry.get("name", provider_id)
    model = MODELS.get(fields["model_id"], fields["model_id"])
    text = PARAGRAPH.format(model=model, provider=provider)
    if entry.get("passes_on"):
        first, _, rest = text.partition(". ")
        second, _, rest2 = rest.partition(". ")
        return f"{first}. {second}. {PASSES_ON_SENTENCE.format(provider=provider)} {rest2}"
    return text


def is_muse_provider(provider: str) -> bool:
    """True when the route's provider is Muse under any of its names (the one Muse rule)."""
    return provider.lower() in ("muse", "meta")


def card_words(fields: dict) -> list[str]:
    """The books section of a consent card: the paragraph first, then the facts of the route."""
    from .common import Refusal

    profile, provider = fields["profile_name"], fields["provider"]
    if route_is_unknown(fields):
        raise Refusal(TEXT["unknown_route"], "consent_unavailable")
    retention = REVIEWED_RETENTION.get((profile, fields["retention_version"])) or TEXT["unknown_retention"]
    if profile == "muse" and provider == "muse":
        words = [TEXT[k] for k in ("recipient", "sharing", "contributor_training" if "contributor" in fields["model_id"].lower()
                                  else "standard_training", "third_party")]
    else:
        if is_muse_provider(provider):
            raise Refusal(TEXT["unreviewed"], "consent_unavailable")
        reviewed = REVIEWED_WORDING.get((profile, fields["wording_version"])) or {}
        words = [reviewed[k] for k in ("recipient", "training") if reviewed.get(k)]
        retention = reviewed.get("retention") or retention
    first = paragraph(fields)
    if (PROVIDERS.get(provider) or {}).get("passes_on"):
        # The passes-on sentence makes the paragraph too long for one books
        # entry, so the card shows it as two: the two decided sentences with
        # the passes-on sentence, then the rest. It still reads right after
        # the paragraph's second sentence.
        sentences = first.split(". ")
        head = ". ".join(sentences[:3]) + "."
        return [head, ". ".join(sentences[3:])] + words + [TEXT[k] for k in ("photo", "guard", "undo", "private")] + [retention]
    return [first] + words + [TEXT[k] for k in ("photo", "guard", "undo", "private")] + [retention]


def route_is_unknown(route) -> bool:
    """True for the route of a request that named no model: the server never makes or accepts its consent."""
    return route["provider"] == UNKNOWN_PROVIDER or route["model_id"] == UNKNOWN_MODEL


def consent_matches_route(consent, route: dict) -> bool:
    if not consent or route_is_unknown(route) or route_is_unknown(consent):
        return False
    return consent["status"] == "live" and all(
        consent[name] == route[name] for name in ("route_digest", "retention_version", "endpoint_host", "model_id"))


#: The profile for every non-Muse route the books server checks. Muse keeps
#: its own profile and host with its own facts; every other provider gets
#: the decided paragraph with its own name and model. The chat program names
#: no host, so a non-Muse route holds no host at all (""), and the card names
#: no host for it. HOSTED_ENDPOINT_HOST is the old placeholder: no route
#: carries it anymore, and the card never shows it.
HOSTED_PROFILE = "hosted"
HOSTED_ENDPOINT_HOST = "models.example.invalid"
MUSE_ENDPOINT_HOST = "api.meta.ai"
UNKNOWN_PROVIDER = "unknown"
UNKNOWN_MODEL = "unknown"


def route_for_request(provider: str | None, model_id: str | None) -> dict:
    """The full route fields for a request's provider and model, digest included.

    The books server calls this with the route text its chat program sent
    with the request, never with a tool argument. A missing or empty side
    becomes the unknown route. Values are cut to the columns of the consent
    table. The engine computes the digest itself, as for the consent card.
    """
    provider = (provider or "").strip() or UNKNOWN_PROVIDER
    model_id = (model_id or "").strip() or UNKNOWN_MODEL
    provider = provider[:60]
    model_id = model_id[:200]
    if provider == "muse":
        return route_fields("muse", "muse", model_id, MUSE_ENDPOINT_HOST, wording_version=WORDING_VERSION)
    return route_fields(HOSTED_PROFILE, provider, model_id, "", wording_version=WORDING_VERSION)
