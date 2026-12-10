"""Multi-provider LLM client used to generate the summaries.

This module isolates everything to do with the HTTP dialogue with a language model
server. The daemon no longer knows any URL, payload format or response
schema: it passes an `LLMProvider` and gets back a normalised triple.

Three adapters are provided:

- ``ollama``    : the API of the school's local server (historical behaviour);
- ``openai``    : ``/v1/chat/completions``, also covers
                  OpenAI-compatible endpoints (vLLM, Groq, Mistral, LM Studio);
- ``anthropic`` : ``/v1/messages``.

Non-negotiable rule: the API key exists only in the environment. The
provider carries only the *name* of the variable (`api_key_env`), and that name is
validated against a whitelist before any resolution — otherwise an
administrator could point a provider at `SECRET_KEY` or
`ENTRA_CLIENT_SECRET` and send the secret, as an authorisation header, to
a third-party server.
"""

import logging
import os
import re
import time
from datetime import datetime, timezone

import requests

logger = logging.getLogger("uvicorn.error")


# Recognised API types. Any value outside this list is refused both when
# creating a provider and at call time.
API_TYPES = ("ollama", "openai", "anthropic")

# Noms de variables d'environnement acceptables pour `api_key_env`.
_API_KEY_ENV_PATTERN = re.compile(r"^(LLM_[A-Z0-9_]+|[A-Z0-9_]+_API_KEY)$")

# Explicit refusal, even if the pattern above were ever widened.
_API_KEY_ENV_DENIED = frozenset(
    {
        "SECRET_KEY",
        "ENTRA_CLIENT_ID",
        "ENTRA_CLIENT_SECRET",
        "ENTRA_TENANT_ID",
        "REDIRECT_URI",
        "ALLOWED_DOMAINS",
    }
)

DEFAULT_TIMEOUT = 120
DEFAULT_SEED = 42

# Anthropic requires `max_tokens`. Summaries of free-text answers are short;
# 4096 leaves room without allowing a disproportionate answer.
DEFAULT_MAX_TOKENS = 4096

ANTHROPIC_VERSION = "2023-06-01"

# Prompt and cap of the generation "ping" (see `ping_generation`): it must
# cost the bare minimum, its answer is never read.
PING_PROMPT = "ping"
PING_MAX_TOKENS = 1

# Below this threshold, the duration measured on the client side does not come from a
# real generation: it is an answer served from the cache. Computing a throughput
# from it would show the user millions of tokens/s.
_MIN_DURATION_FOR_RATE = 0.05


class LLMConfigError(Exception):
    """Misconfigured provider: unknown type, key missing or not allowed.

    Distinct from an HTTP failure: there is nothing to retry, it is the
    configuration that must be fixed.
    """


# ─── Aides ────────────────────────────────────────────────────────────────────


def is_allowed_api_key_env(name):
    """True if `name` is an acceptable environment variable name.

    Used in two places: when validating the administration form and
    just before resolving the key. Both must apply exactly
    the same rule, hence the single function.
    """
    if not name:
        return False
    name = name.strip()
    if name in _API_KEY_ENV_DENIED:
        return False
    return bool(_API_KEY_ENV_PATTERN.match(name))


def resolve_api_key(provider):
    """Returns the value of the provider's key, or raises `LLMConfigError`.

    A provider without `api_key_env` is accepted: some self-hosted Ollama
    servers require no authentication.
    """
    name = (provider.api_key_env or "").strip()
    if not name:
        return None

    if not is_allowed_api_key_env(name):
        raise LLMConfigError(
            f"Nom de variable d'environnement non autorisé pour la clé d'API : {name}"
        )

    value = os.getenv(name)
    if not value:
        # The name is logged, never the value.
        raise LLMConfigError(
            f"La variable d'environnement {name} est absente ou vide. "
            "Ajoutez-la au .env puis redémarrez le daemon."
        )
    return value


def config_problems(provider):
    """Lists what will make every call to the provider fail, without calling it.

    Checks the API type and the key variable's name with the rules of the
    calls themselves; whether the key is present is up to `has_api_key`.
    An empty list therefore does not guarantee that the provider answers.
    """
    problems = []
    if provider.api_type not in API_TYPES:
        problems.append(
            f"type d'API inconnu : {provider.api_type!r} "
            f"(attendu : {', '.join(API_TYPES)})"
        )
    name = (provider.api_key_env or "").strip()
    if name and not is_allowed_api_key_env(name):
        problems.append(
            f"nom de variable non autorisé pour la clé d'API : {name} "
            "(doit commencer par LLM_ ou finir par _API_KEY)"
        )
    return problems


def has_api_key(provider):
    """Says whether the provider's key is present, without revealing its value.

    Feeds the admin's "key present / missing" indicator.
    """
    try:
        resolve_api_key(provider)
    except LLMConfigError:
        return False
    return True


def _base(provider):
    """Returns the provider's base URL, without a trailing slash."""
    return (provider.base_url or "").rstrip("/")


def _url(provider, path):
    """Joins base_url and path without duplicating a possible `/v1` prefix."""
    base = _base(provider)
    if path.startswith("/v1/") and base.endswith("/v1"):
        path = path[3:]
    return f"{base}{path}"


def _check_api_type(provider):
    if provider.api_type not in API_TYPES:
        raise LLMConfigError(
            f"Type d'API inconnu : {provider.api_type!r} "
            f"(attendu : {', '.join(API_TYPES)})"
        )


def _headers(provider):
    """Authentication headers specific to each provider."""
    _check_api_type(provider)
    key = resolve_api_key(provider)
    headers = {"Content-Type": "application/json"}

    if provider.api_type == "anthropic":
        if key:
            headers["x-api-key"] = key
        headers["anthropic-version"] = ANTHROPIC_VERSION
    elif key:
        headers["Authorization"] = f"Bearer {key}"

    return headers


def _metadata(model, created_at, duration_s, eval_count, prompt_count=None):
    """Normalised form of the metadata, shared by the three adapters.

    `eval_count` (tokens generated) and `prompt_count` (tokens consumed as
    input) are the two billed counters: reporting them separately is what
    makes computing a cost possible, input and output never being at the
    same price. `None` when the provider does not expose them — a missing
    counter must stay visible, not become a misleading zero.
    """
    tokens_per_s = None
    if eval_count and duration_s and duration_s >= _MIN_DURATION_FOR_RATE:
        tokens_per_s = eval_count / duration_s

    return {
        "model": model,
        "created_at": created_at,
        "duration_s": duration_s,
        "eval_count": eval_count,
        "prompt_count": prompt_count,
        "tokens_per_s": tokens_per_s,
    }


def format_metadata_text(metadata):
    """Renders the metadata in the form shown to the user.

    Keeps the historical label the daemon produced, degrading
    cleanly when a provider does not expose the token count.
    """
    model = metadata.get("model") or "modèle inconnu"

    created_at = metadata.get("created_at")
    if created_at:
        date_pretty = created_at.strftime("%d/%m/%Y %H:%M")
    else:
        date_pretty = datetime.now().strftime("%d/%m/%Y %H:%M")

    text = f"Réponse synthétisée par {model} le {date_pretty}"

    duration_s = metadata.get("duration_s")
    if duration_s and duration_s >= _MIN_DURATION_FOR_RATE:
        text += f" en {duration_s:.1f}s"

    tokens_per_s = metadata.get("tokens_per_s")
    if tokens_per_s:
        text += f" ({tokens_per_s:.1f} token/s)"

    return text


def _parse_iso(value):
    """Parses an ISO 8601 date, tolerating the `Z` suffix."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _error_metadata(response):
    """Extracts the body of an error response, for diagnosis.

    Providers return a useful message ("invalid_api_key",
    "model_not_found"…): losing it would leave the administrator facing a
    bare HTTP code.
    """
    try:
        return response.json()
    except ValueError:
        return {"body": (response.text or "")[:500]}


# ─── Normalising provider errors ─────────────────────────────────────────────
#
# Each provider reports its failures in a different format: exhausted
# credit is a 429 `insufficient_quota` at OpenAI, a 400 "Your credit
# balance is too low" at Anthropic. Storing that raw JSON in
# `Summary.metadata_text` left the user facing an unreadable trace,
# while the problem — "the account needs topping up" — is solved in one
# sentence. So we classify the error before writing it.

ERROR_QUOTA = "quota"  # exhausted credit / billing: nothing will clear on its own
ERROR_RATE_LIMIT = "rate_limit"  # rate exceeded: transient, can be retried
ERROR_AUTH = "auth"  # key refused
ERROR_MODEL = "model"  # model unknown to the provider
ERROR_SERVER = "server"  # outage on the provider's side
ERROR_UNKNOWN = "unknown"

# Short summary per category, reusable everywhere (summaries, connection
# test). The detail returned by the provider is appended when it exists.
ERROR_LABELS = {
    ERROR_QUOTA: (
        "⚠️ Crédit ou quota épuisé chez le fournisseur : la clé est valide mais "
        "le compte ne peut plus générer. Rechargez le compte ou choisissez un "
        "autre fournisseur."
    ),
    ERROR_RATE_LIMIT: (
        "⏳ Limite de débit atteinte chez le fournisseur. Réessayez dans "
        "quelques minutes."
    ),
    ERROR_AUTH: (
        "🔑 Clé d'API refusée par le fournisseur. Vérifiez la variable "
        "d'environnement configurée."
    ),
    ERROR_MODEL: "❓ Modèle inconnu du fournisseur.",
    ERROR_SERVER: (
        "🛠️ Le fournisseur a renvoyé une erreur interne. Réessayez plus tard."
    ),
    ERROR_UNKNOWN: "Échec de l'appel au fournisseur.",
}

# Detecting exhausted credit in the error code/type and then, failing that, in the
# message. Two separate passes because a rate-limit message
# sometimes mentions the word "quota" without the account being empty.
_QUOTA_CODES = ("insufficient_quota", "billing", "payment", "credit", "quota")
_QUOTA_MESSAGE = re.compile(
    r"credit balance|insufficient (quota|funds|credit)|exceeded your current quota"
    r"|billing|payment required|plans? & billing|solde|crédit",
    re.IGNORECASE,
)
_RATE_LIMIT_CODES = ("rate_limit", "too_many_requests", "overloaded")
_AUTH_CODES = ("invalid_api_key", "authentication", "permission", "unauthorized")
_MODEL_CODES = ("model_not_found", "not_found", "does not exist", "unknown model")

# Beyond this, the provider's detail clutters the display without helping.
_DETAIL_MAX_LENGTH = 200


def _error_fields(payload):
    """Extracts `(code, message)` from an error body, whatever its format.

    Formats seen: ``{"error": {"code"|"type", "message"}}`` (OpenAI,
    Groq, Anthropic), ``{"error": "..."}`` (Ollama), ``{"message": "..."}``
    (Mistral), ``{"detail": "..."}`` (vLLM), and the ``{"body": "..."}`` produced
    by `_error_metadata` when the response is not even JSON.
    """
    if not isinstance(payload, dict):
        return "", str(payload or "")

    error = payload.get("error")
    if isinstance(error, dict):
        code = error.get("code") or error.get("type") or ""
        message = error.get("message") or ""
    elif isinstance(error, str):
        code, message = "", error
    else:
        code, message = "", ""

    if not message:
        # Some providers (Anthropic) carry the type at the root.
        message = payload.get("message") or payload.get("detail") or payload.get("body") or ""
    if not code:
        code = payload.get("type") or payload.get("code") or ""

    return str(code), str(message)


def classify_error(status_code, payload):
    """Puts an error response into one of the `ERROR_*` categories.

    The HTTP code alone is not enough: OpenAI returns 429 both for an
    exceeded rate (transient) and for exhausted credit (blocking), and
    Anthropic announces exhausted credit as a 400. So we look first at what
    the response body says, the HTTP code serving only as a fallback.
    """
    code, message = _error_fields(payload)
    code_lower = code.lower()

    # Rate before quota: "rate_limit" is explicit, whereas a rate-limit
    # message may mention the word "quota" in passing.
    if any(needle in code_lower for needle in _RATE_LIMIT_CODES):
        return ERROR_RATE_LIMIT

    if any(needle in code_lower for needle in _QUOTA_CODES):
        return ERROR_QUOTA
    if _QUOTA_MESSAGE.search(message):
        return ERROR_QUOTA
    # 402 Payment Required: unambiguous, whatever the body.
    if status_code == 402:
        return ERROR_QUOTA

    if any(needle in code_lower for needle in _AUTH_CODES) or status_code in (401, 403):
        return ERROR_AUTH
    if any(needle in code_lower for needle in _MODEL_CODES) or status_code == 404:
        return ERROR_MODEL
    if status_code == 429:
        return ERROR_RATE_LIMIT
    if status_code and status_code >= 500:
        return ERROR_SERVER

    return ERROR_UNKNOWN


def format_error_text(provider, model, status_code, payload):
    """Renders a generation error in readable form, for `metadata_text`.

    The provider's raw JSON is meant for the logs; what is stored in the
    database and read back by a manager must say what to do.
    """
    kind = classify_error(status_code, payload)
    text = f"{ERROR_LABELS[kind]} (fournisseur {provider.name}"
    if model:
        text += f", modèle {model}"
    if status_code:
        text += f", HTTP {status_code}"
    text += ")"

    _, detail = _error_fields(payload)
    detail = " ".join(detail.split())  # a multi-line error fits on one line
    if detail:
        if len(detail) > _DETAIL_MAX_LENGTH:
            detail = detail[:_DETAIL_MAX_LENGTH].rstrip() + "…"
        text += f" Détail : {detail}"

    return text


def _post(provider, path, payload, session, timeout):
    """POST shared by the three adapters, timed on the client side.

    The timer serves as a fallback when the provider exposes no duration
    (OpenAI and Anthropic): a measured duration is better than an invented throughput.
    """
    http = session or requests
    started = time.monotonic()
    response = http.post(
        _url(provider, path),
        headers=_headers(provider),
        json=payload,
        timeout=timeout,
    )
    return response, time.monotonic() - started


# ─── Adapters: model check ──────────────────────────────────────────────────


def _list_models(provider, session):
    """Returns the list of model identifiers the provider exposes."""
    http = session or requests

    if provider.api_type == "ollama":
        path, extract = "/api/tags", lambda d: [m["name"] for m in d.get("models", [])]
    else:
        # OpenAI and Anthropic both expose GET /v1/models -> {"data": [...]}
        path, extract = "/v1/models", lambda d: [m["id"] for m in d.get("data", [])]

    response = http.get(_url(provider, path), headers=_headers(provider), timeout=30)
    response.raise_for_status()
    return extract(response.json())


def list_models(provider, session=None):
    """Returns the list of models the provider exposes (connection test).

    Public wrapper of `_list_models`: validates the API type first. Used by the
    admin's "Test connection" button, which checks in this way that
    the provider's URL and key answer. Raises `LLMConfigError` if
    misconfigured, lets `requests` exceptions propagate if the server is unreachable.
    """
    _check_api_type(provider)
    return _list_models(provider, session)


def check_model(provider, model, session=None):
    """True if `model` is available at `provider`.

    Raises `LLMConfigError` if the provider is misconfigured, and lets
    `requests` exceptions propagate if the server is unreachable: these two
    situations must be told apart by the caller.
    """
    _check_api_type(provider)
    available = _list_models(provider, session)

    if model in available:
        return True

    logger.warning(
        "Modèle %s introuvable chez %s (%d modèles disponibles)",
        model,
        provider.name,
        len(available),
    )
    return False


# ─── Adapters: generation ───────────────────────────────────────────────────


def _ask_ollama(provider, model, prompt, session, timeout, seed, max_tokens):
    options = {"seed": seed}
    if max_tokens:
        options["num_predict"] = max_tokens
    payload = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "options": options,
    }
    response, elapsed = _post(provider, "/api/generate", payload, session, timeout)

    if response.status_code != 200:
        return None, _error_metadata(response), response.status_code

    data = response.json()
    # `context` is the model's state vector: large and useless here.
    data.pop("context", None)

    text = data.get("response")
    if not text:
        return None, data, response.status_code

    # Ollama compte en nanosecondes.
    total_duration = data.get("total_duration")
    duration_s = total_duration / 1_000_000_000 if total_duration else elapsed

    eval_count = data.get("eval_count")
    eval_duration = data.get("eval_duration")
    metadata = _metadata(
        model=data.get("model") or model,
        created_at=_parse_iso(data.get("created_at")),
        duration_s=duration_s,
        eval_count=eval_count,
        prompt_count=data.get("prompt_eval_count"),
    )
    # Ollama's throughput is computed on the generation phase alone, not on the
    # total duration: we overwrite the default value when the info is present.
    # This duration comes from the server, so it stays correct even when served from the cache.
    if eval_count and eval_duration:
        metadata["tokens_per_s"] = eval_count / (eval_duration / 1_000_000_000)

    return text, metadata, response.status_code


def _ask_openai(provider, model, prompt, session, timeout, seed, max_tokens):
    # Some OpenAI-compatible providers (Mistral in particular) validate the
    # request body strictly and return a 422 for any field
    # outside the schema, `seed` included. As for Anthropic below, we therefore do not
    # send it: it is only a reproducibility convenience, never a guarantee
    # relied on elsewhere in the application.
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
    }
    if max_tokens:
        payload["max_tokens"] = max_tokens
    response, elapsed = _post(
        provider, "/v1/chat/completions", payload, session, timeout
    )

    if response.status_code != 200:
        return None, _error_metadata(response), response.status_code

    data = response.json()
    choices = data.get("choices") or []
    text = choices[0].get("message", {}).get("content") if choices else None
    if not text:
        return None, data, response.status_code

    created = data.get("created")
    created_at = (
        datetime.fromtimestamp(created, tz=timezone.utc) if created else None
    )

    usage = data.get("usage") or {}
    metadata = _metadata(
        model=data.get("model") or model,
        created_at=created_at,
        duration_s=elapsed,
        eval_count=usage.get("completion_tokens"),
        prompt_count=usage.get("prompt_tokens"),
    )
    return text, metadata, response.status_code


def _ask_anthropic(provider, model, prompt, session, timeout, seed, max_tokens):
    # Anthropic exposes no `seed` parameter: reproducibility is
    # approximated with zero temperature.
    payload = {
        "model": model,
        "max_tokens": max_tokens or DEFAULT_MAX_TOKENS,
        "temperature": 0,
        "messages": [{"role": "user", "content": prompt}],
    }
    response, elapsed = _post(provider, "/v1/messages", payload, session, timeout)

    if response.status_code != 200:
        return None, _error_metadata(response), response.status_code

    data = response.json()
    blocks = data.get("content") or []
    text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
    if not text:
        return None, data, response.status_code

    usage = data.get("usage") or {}
    metadata = _metadata(
        model=data.get("model") or model,
        created_at=None,  # non fourni par l'API
        duration_s=elapsed,
        eval_count=usage.get("output_tokens"),
        prompt_count=usage.get("input_tokens"),
    )
    return text, metadata, response.status_code


_ADAPTERS = {
    "ollama": _ask_ollama,
    "openai": _ask_openai,
    "anthropic": _ask_anthropic,
}


def ask_model(
    provider,
    model,
    prompt,
    session=None,
    timeout=DEFAULT_TIMEOUT,
    seed=DEFAULT_SEED,
    max_tokens=None,
):
    """Queries the provider and returns `(text, metadata, HTTP code)`.

    `text` is `None` when generation failed; `metadata` then holds
    the provider's raw response, useful for diagnosis. Raises
    `LLMConfigError` if the provider is misconfigured.

    `max_tokens` caps the answer. Summaries leave it at `None` (no
    limit besides the one Anthropic imposes); only `ping_generation`'s ping
    uses it, to pay for a single token.
    """
    _check_api_type(provider)
    return _ADAPTERS[provider.api_type](
        provider, model, prompt, session, timeout, seed, max_tokens
    )


def ping_generation(provider, model, session=None, timeout=30):
    """Checks that the account can really *generate*, not just answer.

    `list_models` is not enough to validate a provider: at OpenAI as
    at Anthropic, the model list still answers normally with a
    zero balance. Only a generation call reveals exhausted credit
    — hence this one-token ping, whose answer is never read.

    Returns `(ok, kind, message)`: `kind` and `message` are `None` on
    success, otherwise `kind` is one of the `ERROR_*` constants and `message` the
    matching readable text.
    """
    _check_api_type(provider)
    _, payload, status_code = ask_model(
        provider,
        model,
        PING_PROMPT,
        session=session,
        timeout=timeout,
        max_tokens=PING_MAX_TOKENS,
    )

    # An empty answer with a 200 is enough: generation is allowed, which is
    # all this ping tries to establish.
    if status_code == 200:
        return True, None, None

    kind = classify_error(status_code, payload)
    return False, kind, format_error_text(provider, model, status_code, payload)


def build_cache_session(path="cache_llm.db"):
    """Builds the cached HTTP session the daemon uses.

    `match_headers=True` puts the authentication headers into the
    cache key: two distinct providers sharing the same URL therefore do not
    step on each other.
    """
    import requests_cache

    return requests_cache.CachedSession(
        path,
        allowable_methods=["GET", "POST"],
        expire_after=requests_cache.NEVER_EXPIRE,
        match_headers=True,
    )
