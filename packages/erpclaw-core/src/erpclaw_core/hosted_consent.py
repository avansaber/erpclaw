"""Read hosted consent only when its granting evidence remains verifiable."""
from __future__ import annotations

import ipaddress
import json
import re

from sqlalchemy import inspect, select, text
from sqlalchemy.engine import Connection, RowMapping

from . import dialect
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
    "guard": ("We check key formats in chat, full-screen file searches, queued edits, upload names, client IDs, "
              "books replies and OpenAI Chat requests. For a move-in file, the check reads every row. "
              "A photo or PDF you attach may be sent without this check. "
              "Give a key only in the secure field, never in the chat."),
    "undo": "What is sent to the model's provider can't be recalled.",
    "withdraw": "On updated books, someone who can approve this consent can withdraw it on the signed-in Waiting page. "
                "Real books ask again at the next check for this connection. Books marked for tests or demos skip that check.",
    "given_elsewhere": ("This model was approved on another card, so this card is not needed any more. "
                        "Nothing was saved with it."),
    "private": "If you decline, the assistant cannot use this model with your books.",
    "older_words": "The words of this consent changed. Ask again, and a new card comes.",
    "unknown_retention": ("These books do not know how long the provider keeps what is sent. "
                          "Look in the provider's own terms."),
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
    dialect.hosted_consent_commit(conn, approval_id, company_id, route_digest)

#: The decided paragraph that leads every hosted route's consent card, with the model and the provider filled in
#: by code from the route. The card shows it as two books entries, each within the card's bound: what the model
#: reads and whose terms apply, then what waits for the approval. The chat program asks the books server before
#: every request to a model's provider, and sends nothing (not what the person types, not a photo or a file, not the
#: conversation so far) until a live consent covers the request's route, also while the company's setup is pending;
#: the books server holds back every books answer for that route until then. Every way in makes its requests through
#: that one check: the chat page, the full-screen chat, and the commands `erpclaw run` (with files too), `erpclaw
#: mini` and `erpclaw acp`; the second entry names them.
PARAGRAPH = ("To answer you, {model} from {provider} reads the parts of your books that each question needs: "
             "names, amounts, dates and documents. That data goes to {provider}, and its own terms apply to "
             "it.",
             "Nothing goes to {provider} until you approve: not what you type, not a photo or file you add, and "
             "not your books' answers to {model}. The chat page, the full-screen chat, and the erpclaw run, mini "
             "and acp commands all check for your approval before every request.")
#: The consent wording version every new route carries. It enters the route digest (route_fields), and a live
#: consent counts only for a route of the same digest (consent_matches_route), so new words ask again. Version 2
#: names the model and its company by their display names. Version 3 adds the photo sentence. Version 4 says only
#: what the code does: what waits for the approval, which inputs the key check covers, and no way to withdraw.
#: Version 5 says that nothing goes to the provider before the approval, what the person types and a photo or file
#: included: the chat program checks the consent before every request, and the words name each way in that checks
#: (the chat page, the full-screen chat, and the run, mini and acp commands).
#: Version 6 limits the key sentence to the formats the check knows and to what the card shows of a move-in file.
#: A consent given under an earlier version no longer matches, so the books ask for it once more for each hosted
#: model they are used with. Version 7 says the data goes to the provider the settings name, with no claim that
#: the provider is a separate company (a local model has none).
#: Version 8 says key formats are checked in what a person types, in full-screen file searches, in queued
#: edits, in upload names, in client IDs, in books replies and in OpenAI Chat requests, and that a photo
#: or PDF attached may go without that check. Version 9 names more providers and models by their display names
#: (OpenAI, Google, xAI, Ollama Cloud and Ollama; GPT-5.4 mini, Gemini 3.5 Flash, Grok 4.3 and Gemma 4 31B) and
#: gives the Ollama model that runs on this computer its own two sentences. Version 10 adds that for a move-in file
#: the key check reads every row. Version 11 says in plain words that the books do not know how long the provider
#: keeps what is sent, and points to the provider's own terms.
WORDING_VERSION = "11"


def words_are_current(args: dict) -> bool:
    """Whether a consent card carries the words of now. A card of other words never becomes the live consent: its
    route digest names words that no request carries, and its Yes would withdraw the consent of the words now."""
    return args.get("wording_version") == WORDING_VERSION


def older_words_refusal():
    """The end of a consent card whose words are not the words of now, at its Yes or at a Yes on a newer card. Its
    code is not `superseded`, so the card shows these words and not the line of a card that a newer one replaced."""
    from .common import Refusal

    return Refusal(TEXT["older_words"], "consent_unavailable")


def words_older(version: object, than: object) -> bool:
    """Whether a card's wording version is older than another one: a lower number, or not a number at all."""
    if version == than:
        return False
    try:
        return int(str(version)) < int(str(than))
    except ValueError:
        return True

#: Display names for the consent paragraph, keyed by the ids the route
#: carries (rule 6: never the owner's words). Providers map to their company
#: name; "passes_on" marks a provider that forwards the request to the
#: model's own provider. Models map to their display name. An id not listed
#: here is shown as sent; Muse's model ids are not listed and show as sent.
#: The display name of the company behind the Muse route, used by the
#: paragraph, is PROVIDERS["muse"]["name"]. The card's facts (TEXT) name no provider.
PROVIDERS = {
    "anthropic": {"name": "Anthropic"},
    "openai": {"name": "OpenAI"},
    "google": {"name": "Google"},
    "xai": {"name": "xAI"},
    "ollama-cloud": {"name": "Ollama Cloud"},
    "ollama-local": {"name": "Ollama"},
    "openrouter": {"name": "OpenRouter", "passes_on": True},
    "muse": {"name": "Meta"},
}
MODELS = {
    "claude-sonnet-5-5": "Claude Sonnet 5.5",
    "claude-haiku-5-5": "Claude Haiku 5.5",
    "gpt-5.4-mini": "GPT-5.4 mini",
    "gemini-3.5-flash": "Gemini 3.5 Flash",
    "grok-4.3": "Grok 4.3",
    "gemma4:31b": "Gemma 4 31B",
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

# Every route's card shows the paragraph. Muse's route adds the facts in TEXT, the third-party wording among them;
# words in REVIEWED_WORDING apply only to the profile and wording version they are kept under.
def route_fields(profile_name: str, provider: str, model_id: str, endpoint_host: str,
                 *, route_version: str = "1", retention_version: str = "1", wording_version: str = WORDING_VERSION) -> dict:
    import hashlib
    fields = dict(profile_name=profile_name, provider=provider, model_id=model_id, endpoint_host=endpoint_host,
                  route_version=route_version, retention_version=retention_version, wording_version=wording_version)
    fields["route_digest"] = hashlib.sha256(json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return fields


def paragraph_parts(fields: dict) -> list[str]:
    """The decided paragraph for one route as the card shows it: its two first sentences (with the passes-on
    sentence after them for a provider that passes the request on), then what waits for the approval."""
    provider_id = fields["provider"]
    entry = PROVIDERS.get(provider_id) or {}
    provider = entry.get("name", provider_id)
    model = MODELS.get(fields["model_id"], fields["model_id"])
    if is_local_ollama(fields):
        return [f"{model} runs on this computer in {provider} and reads the parts of your books your question needs.",
                "This route can answer without hosted-model approval. Changes follow your books’ approval rules."]
    head, tail = (part.format(model=model, provider=provider) for part in PARAGRAPH)
    if entry.get("passes_on"):
        head = f"{head} {PASSES_ON_SENTENCE.format(provider=provider)}"
    return [head, tail]


def paragraph(fields: dict) -> str:
    """The decided paragraph for one route: its model and the company that provides it."""
    return " ".join(paragraph_parts(fields))


def is_muse_provider(provider: str) -> bool:
    """True when the route's provider is Muse under any of its names (the one Muse rule)."""
    return provider.lower() in ("muse", "meta")


def card_words(fields: dict) -> list[str]:
    """The books section of a consent card: the paragraph first, then the facts of the route."""
    from .common import Refusal

    profile, provider = fields["profile_name"], fields["provider"]
    if route_is_unknown(fields):
        raise Refusal(TEXT["unknown_route"], "consent_unavailable")
    if is_local_ollama(fields):
        return paragraph_parts(fields)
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
    return (paragraph_parts(fields) + words + [TEXT[k] for k in ("photo", "guard", "undo", "withdraw", "private")]
            + [retention])


def route_is_unknown(route) -> bool:
    """True for the route of a request that named no model: the server never makes or accepts its consent."""
    return route["provider"] == UNKNOWN_PROVIDER or route["model_id"] == UNKNOWN_MODEL


def is_local_ollama(route: dict) -> bool:
    """The route reserved for the keyless Ollama adapter on loopback."""
    return (route["provider"], route["model_id"], route["endpoint_host"]) == (
        "ollama-local", "gpt-oss:20b", "127.0.0.1")


def consent_matches_route(consent, route: dict) -> bool:
    if not consent or route_is_unknown(route) or route_is_unknown(consent):
        return False
    return consent["status"] == "live" and all(
        consent[name] == route[name] for name in ("route_digest", "retention_version", "endpoint_host", "model_id"))


#: The profile for every non-Muse route the books server checks. Muse keeps
#: its own profile and its fixed host with its own facts; every other provider
#: gets the decided paragraph with its own name and model. The chat program
#: marks its keyless loopback transport. Every other non-Muse route carries the
#: host and port that the chat program sends its requests to, so a consent holds
#: for that address alone; a route with no readable address is refused. A Muse
#: route shows and keeps its fixed host, and counts only when the chat program
#: sends to that host on port 443, so what its card says stays true.
#: HOSTED_ENDPOINT_HOST is the old placeholder: no route carries it anymore, and
#: the card never shows it.
HOSTED_PROFILE = "hosted"
HOSTED_ENDPOINT_HOST = "models.example.invalid"
MUSE_ENDPOINT_HOST = "api.meta.ai"
UNKNOWN_PROVIDER = "unknown"
UNKNOWN_MODEL = "unknown"
#: The width of the consent table's address column.
ENDPOINT_HOST_MAX = 253
_ADDRESS = re.compile(r"(?:\[([0-9a-f:.]+)\]|[a-z0-9_-]+(?:\.[a-z0-9_-]+)*\.?):([1-9][0-9]{0,4})")


def endpoint_address(value: object) -> str | None:
    """The address the chat program sent, as `host:port` in lower case with an IPv6 host in brackets, or None.

    The port is always written, so no value here ever equals the bare host of the keyless local route. A value with
    a scheme, path, query or login is no address, and nothing of it is kept.
    """
    if not isinstance(value, str) or len(value) > ENDPOINT_HOST_MAX or not value.isascii():
        return None
    text = value.lower()
    found = _ADDRESS.fullmatch(text)
    if found is None or int(found.group(2)) > 65535:
        return None
    if found.group(1) is not None:
        try:
            ipaddress.IPv6Address(found.group(1))
        except ValueError:
            return None
    return text


def route_for_request(provider: str | None, model_id: str | None, *, keyless_loopback: object = None,
                      endpoint: object = None) -> dict:
    """The full route fields for a request's provider and model, digest included.

    The books server calls this with the route text its chat program sent
    with the request, never with a tool argument. A missing or empty side
    becomes the unknown route. Provider and model are cut to the columns of the
    consent table. The address is never cut: one that cannot be read leaves the
    host empty, which the server refuses. So does a Muse request that goes
    anywhere but its fixed host on port 443. The engine computes the digest
    itself, as for the consent card.
    """
    if (provider, model_id, keyless_loopback) == ("ollama-local", "gpt-oss:20b", "127.0.0.1"):
        return route_fields(HOSTED_PROFILE, provider, model_id, "127.0.0.1")
    provider = (provider or "").strip() or UNKNOWN_PROVIDER
    model_id = (model_id or "").strip() or UNKNOWN_MODEL
    provider = provider[:60]
    model_id = model_id[:200]
    if provider == "muse":
        host = MUSE_ENDPOINT_HOST if endpoint_address(endpoint) == f"{MUSE_ENDPOINT_HOST}:443" else ""
        return route_fields("muse", "muse", model_id, host, wording_version=WORDING_VERSION)
    return route_fields(HOSTED_PROFILE, provider, model_id, endpoint_address(endpoint) or "",
                        wording_version=WORDING_VERSION)
