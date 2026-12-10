"""Administration des fournisseurs LLM."""

import os
from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from requests.exceptions import RequestException
from sqlmodel import func, select
from oceens.core.auth import get_current_user
from oceens.core.database import SessionDep
from oceens.models import LLMProvider, Prompt, Role, User
from oceens.core.dependencies import logger, templates
from oceens.services.llm_client import (
    ERROR_AUTH,
    ERROR_QUOTA,
    LLMConfigError,
    list_models,
    ping_generation,
)

backend_router = APIRouter(tags=["Backend"], prefix="/backend")


@backend_router.get("/providers", response_class=HTMLResponse)
def backend_providers(request: Request, session: SessionDep):
    """Lists every LLM provider with the status of its key.

    Shows a table with:
    - Each provider's info (name, API type, URL, etc)
    - Indicator: env key present in the system or not
    - Number of prompts that use this provider
    - Edit/Delete buttons (delete blocked if prompts use this provider)
    """
    # 1. Check that the user is signed in
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/")

    # 2. Get the user's roles from the database
    roles_query = session.exec(
        select(func.group_concat(Role.role))
        .join(User, Role.user_id == User.user_id, isouter=True)
        .where(User.mail == user["email"].casefold())
    ).first()
    roles = roles_query.split(",") if roles_query else ["student"]

    # 3. Check that they are an admin - otherwise redirect them
    if "admin" not in roles:
        return RedirectResponse(url="/")

    # 4. Load every provider from the database, sorted by ID
    providers = session.exec(select(LLMProvider).order_by(LLMProvider.provider_id)).all()

    # 5. For each provider, enrich the data with useful info
    provider_data = []
    for provider in providers:
        # Check whether the env key (e.g. OPENAI_API_KEY) exists in the environment
        # Important: we never read the VALUE, only whether it exists
        key_present = os.getenv(provider.api_key_env) is not None

        # Count how many prompts use this provider
        # Useful to prevent deletion if the provider is referenced
        prompt_count = session.exec(
            select(func.count(Prompt.prompt_id)).where(
                Prompt.provider_id == provider.provider_id
            )
        ).first() or 0

        # Build a dict with the enriched info for the template
        provider_data.append({
            "provider": provider,  # L'objet fournisseur complet
            "key_present": key_present,  # Boolean: key present or not
            "prompt_count": prompt_count,  # Nombre: combien de prompts l'utilisent
        })

    # 6. Return the HTML template with the data
    return templates.TemplateResponse(request, "backend/llm/providers.html", {
        "request": request,
        "providers": provider_data,
    })


@backend_router.get("/providers/new", response_class=HTMLResponse)
def backend_provider_new(request: Request, session: SessionDep):
    """Formulaire de crÃ©ation d'un nouveau fournisseur."""
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/")

    roles_query = session.exec(
        select(func.group_concat(Role.role))
        .join(User, Role.user_id == User.user_id, isouter=True)
        .where(User.mail == user["email"].casefold())
    ).first()
    roles = roles_query.split(",") if roles_query else ["student"]

    if "admin" not in roles:
        return RedirectResponse(url="/")

    return templates.TemplateResponse(request, "backend/llm/provider_form.html", {
        "request": request,
        "provider": None,
    })


# Whitelist pour api_key_env
ALLOWED_API_KEY_PATTERNS = ("LLM_", "_API_KEY")


def _validate_api_key_env(value: str) -> tuple[bool, str]:
    """Validates the environment variable's name against a whitelist.

    Critical security: prevent a malicious admin from pointing a provider
    at a sensitive key (SECRET_KEY, ENTRA_CLIENT_SECRET, etc) and leaking it
    to an external server.

    The key itself is never displayed, but if the admin were allowed to point
    at any variable, they could steal the system's secrets.

    Returns: (is_valid: bool, error_message: str)
    """
    # Check that the variable is not empty
    if not value:
        return False, "La variable d'environnement est requise"

    # Check the format: only uppercase letters, digits, underscores
    # "value.replace("_", "").isalnum()" = once underscores are removed, is it alphanumeric?
    # "not value.isupper()" = does it contain at least one lowercase letter?
    if not value.replace("_", "").isalnum() or not value.isupper():
        return False, "Doit contenir uniquement des majuscules, chiffres et underscores"

    # Check that it starts with LLM_ OR ends with _API_KEY
    # Accepted examples: LLM_API_KEY, OPENAI_API_KEY, LLM_ANTHROPIC_KEY
    if not any(value.startswith(p) or value.endswith(p) for p in ALLOWED_API_KEY_PATTERNS):
        return False, f"Doit commencer par LLM_ ou finir par _API_KEY"

    # Blacklist: forbid sensitive system variables
    forbidden = ("SECRET_KEY", "ENTRA_CLIENT_ID", "ENTRA_CLIENT_SECRET", "ENTRA_TENANT_ID")
    if value in forbidden:
        return False, f"La variable {value} est rÃ©servÃ©e au systÃ¨me"

    # All good!
    return True, ""


@backend_router.post("/providers/create")
def create_provider(
    request: Request,
    session: SessionDep,
    name: str = Form(...),  # LibellÃ© du fournisseur (ex: "OpenAI")
    api_type: str = Form(...),  # Type: "ollama", "openai", ou "anthropic"
    base_url: str = Form(...),  # URL racine (ex: https://api.openai.com)
    api_key_env: str = Form(...),  # Nom var env (ex: OPENAI_API_KEY)
    default_model: str = Form(""),  # Default model (optional)
    is_active: bool = Form(False),  # Provider active or not?
):
    """Creates a new LLM provider after validation.

    Steps:
    1. Check that the user is authenticated and an admin
    2. Validate api_key_env against the security whitelist
    3. Check that the name is unique
    4. Create the object and save it in the database
    5. Redirect to the list with a success message
    """
    # 1. AUTHENTIFICATION
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/")

    # Get the roles
    roles_query = session.exec(
        select(func.group_concat(Role.role))
        .join(User, Role.user_id == User.user_id, isouter=True)
        .where(User.mail == user["email"].casefold())
    ).first()
    roles = roles_query.split(",") if roles_query else ["student"]

    # VÃ©rifier admin - sinon refuser avec 403 (Forbidden)
    if "admin" not in roles:
        return RedirectResponse(url="/", status_code=403)

    # 2. VALIDATION - api_key_env
    # Call the validation function with the whitelist
    valid, error_msg = _validate_api_key_env(api_key_env)
    if not valid:
        # If validation fails, return the form with the error message
        return templates.TemplateResponse(request, "backend/llm/provider_form.html", {
            "request": request,
            "provider": None,
            "error": error_msg,
        }, status_code=400)  # 400 = Bad Request

    # 3. VALIDATION - Unique name
    # Check that no other provider has this name
    existing = session.exec(
        select(LLMProvider).where(LLMProvider.name == name)
    ).first()
    if existing:
        # If the name already exists, refuse the creation
        return templates.TemplateResponse(request, "backend/llm/provider_form.html", {
            "request": request,
            "provider": None,
            "error": f"Un fournisseur nommÃ© '{name}' existe dÃ©jÃ ",
        }, status_code=400)

    # 4. CREATION
    # Create the LLMProvider object from the form data
    provider = LLMProvider(
        name=name,
        api_type=api_type,
        base_url=base_url.rstrip("/"),  # Normalisation: remove the trailing /
        api_key_env=api_key_env,
        # If default_model is empty, set it to None (not an empty string)
        default_model=default_model if default_model else None,
        is_active=is_active,
    )
    # Add to the session and commit
    session.add(provider)
    session.commit()  # Persister en base

    # 5. REDIRECT
    # 303 redirect (See Other) to the list with a success parameter
    # The ?success=created parameter lets the template show a message
    return RedirectResponse(url="/backend/providers?success=created", status_code=303)


@backend_router.get("/providers/{provider_id}/edit", response_class=HTMLResponse)
def backend_provider_edit(request: Request, provider_id: int, session: SessionDep):
    """Edit form for an existing provider.

    Reuses the same template as creation, but passes it the
    provider to edit (the template then switches to edit mode).
    """
    # 1. AUTHENTIFICATION + contrÃ´le admin
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/")

    roles_query = session.exec(
        select(func.group_concat(Role.role))
        .join(User, Role.user_id == User.user_id, isouter=True)
        .where(User.mail == user["email"].casefold())
    ).first()
    roles = roles_query.split(",") if roles_query else ["student"]

    if "admin" not in roles:
        return RedirectResponse(url="/")

    # 2. Load the provider; not found → back to the list with an error
    provider = session.get(LLMProvider, provider_id)
    if not provider:
        return RedirectResponse(
            url="/backend/providers?error=introuvable", status_code=303
        )

    # 3. Show the form pre-filled with the provider
    return templates.TemplateResponse(request, "backend/llm/provider_form.html", {
        "request": request,
        "provider": provider,
    })


@backend_router.post("/providers/{provider_id}/update")
def update_provider(
    request: Request,
    provider_id: int,
    session: SessionDep,
    name: str = Form(...),  # LibellÃ© du fournisseur (ex: "OpenAI")
    api_type: str = Form(...),  # Type: "ollama", "openai", ou "anthropic"
    base_url: str = Form(...),  # URL racine (ex: https://api.openai.com)
    api_key_env: str = Form(...),  # Nom var env (ex: OPENAI_API_KEY)
    default_model: str = Form(""),  # Default model (optional)
    is_active: bool = Form(False),  # Provider active or not?
):
    """Updates an existing LLM provider after validation.

    Steps:
    1. Check that the user is authenticated and an admin
    2. Load the provider to edit
    3. Validate api_key_env against the security whitelist
    4. Check that the name stays unique (excluding this provider)
    5. Apply the changes and save
    6. Redirect to the list with a success message
    """
    # 1. AUTHENTIFICATION
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/")

    roles_query = session.exec(
        select(func.group_concat(Role.role))
        .join(User, Role.user_id == User.user_id, isouter=True)
        .where(User.mail == user["email"].casefold())
    ).first()
    roles = roles_query.split(",") if roles_query else ["student"]

    # VÃ©rifier admin - sinon refuser avec 403 (Forbidden)
    if "admin" not in roles:
        return RedirectResponse(url="/", status_code=403)

    # 2. Charger le fournisseur Ã  modifier
    provider = session.get(LLMProvider, provider_id)
    if not provider:
        return RedirectResponse(
            url="/backend/providers?error=introuvable", status_code=303
        )

    # 3. VALIDATION - api_key_env (same rule as for creation)
    valid, error_msg = _validate_api_key_env(api_key_env)
    if not valid:
        return templates.TemplateResponse(request, "backend/llm/provider_form.html", {
            "request": request,
            "provider": provider,
            "error": error_msg,
        }, status_code=400)  # 400 = Bad Request

    # 4. VALIDATION - Unique name, excluding THIS provider
    #    (otherwise we would block ourselves by keeping the same name)
    existing = session.exec(
        select(LLMProvider).where(
            LLMProvider.name == name,
            LLMProvider.provider_id != provider_id,
        )
    ).first()
    if existing:
        return templates.TemplateResponse(request, "backend/llm/provider_form.html", {
            "request": request,
            "provider": provider,
            "error": f"Un autre fournisseur nommÃ© '{name}' existe dÃ©jÃ ",
        }, status_code=400)

    # 5. MISE Ã€ JOUR des champs
    provider.name = name
    provider.api_type = api_type
    provider.base_url = base_url.rstrip("/")  # Normalisation: enlever le / final
    provider.api_key_env = api_key_env
    provider.default_model = default_model if default_model else None
    provider.is_active = is_active
    session.add(provider)
    session.commit()  # Persister les modifications

    # 6. REDIRECT to the list with a success message
    return RedirectResponse(url="/backend/providers?success=updated", status_code=303)


@backend_router.post("/providers/{provider_id}/delete")
def delete_provider(request: Request, provider_id: int, session: SessionDep):
    """Deletes a provider, unless a prompt references it (409).

    Same lock principle as for prompts used by summaries:
    deletion is refused as long as at least one prompt points at this
    provider, so as not to break those prompts' configuration.
    """
    # 1. AUTHENTIFICATION + contrÃ´le admin
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/")

    roles_query = session.exec(
        select(func.group_concat(Role.role))
        .join(User, Role.user_id == User.user_id, isouter=True)
        .where(User.mail == user["email"].casefold())
    ).first()
    roles = roles_query.split(",") if roles_query else ["student"]

    if "admin" not in roles:
        return RedirectResponse(url="/", status_code=403)

    # 2. Load the provider; not found → back to the list with an error
    provider = session.get(LLMProvider, provider_id)
    if not provider:
        return RedirectResponse(
            url="/backend/providers?error=introuvable", status_code=303
        )

    # 3. LOCK: refuse if at least one prompt uses this provider
    in_use = session.exec(
        select(Prompt).where(Prompt.provider_id == provider_id).limit(1)
    ).first()
    if in_use:
        return RedirectResponse(
            url="/backend/providers?error=utilise_par_prompt", status_code=303
        )

    # 4. SUPPRESSION
    session.delete(provider)
    session.commit()

    # 5. REDIRECT to the list with a success message
    return RedirectResponse(url="/backend/providers?success=deleted", status_code=303)


@backend_router.get("/providers/{provider_id}/test")
def test_provider(request: Request, provider_id: int, session: SessionDep):
    """Tests a provider: lists its models, then checks that it can generate.

    Called by fetch from the list. Two steps, because listing the models
    proves nothing about billing: at OpenAI as at Anthropic, GET
    /v1/models still answers perfectly with a zero balance. So we follow
    with a one-token generation ping, the only way to see exhausted credit
    before the daemon discovers it in the middle of a summaries campaign.

    Returns {"ok": true, "count": N} if everything answers, {"ok": false, "error": ...}
    otherwise. Configuration causes (key, URL, exception) stay generic
    on the browser side and detailed in the logs; exhausted credit, however, is
    announced explicitly — it is precisely the information the administrator
    needs, and it reveals no secret.
    """
    # 1. AUTHENTIFICATION + contrÃ´le admin
    user = get_current_user(request)
    if not user:
        return JSONResponse({"ok": False, "error": "Non authentifiÃ©."}, status_code=401)

    roles_query = session.exec(
        select(func.group_concat(Role.role))
        .join(User, Role.user_id == User.user_id, isouter=True)
        .where(User.mail == user["email"].casefold())
    ).first()
    roles = roles_query.split(",") if roles_query else ["student"]

    if "admin" not in roles:
        return JSONResponse({"ok": False, "error": "AccÃ¨s refusÃ©."}, status_code=403)

    # 2. Charger le fournisseur
    provider = session.get(LLMProvider, provider_id)
    if not provider:
        return JSONResponse({"ok": False, "error": "Fournisseur introuvable."}, status_code=404)

    # 3. Try to list the models (read-only connection test)
    try:
        models = list_models(provider)
    except LLMConfigError as error:
        # Mauvaise config (clÃ© absente/non autorisÃ©e, type d'API inconnu)
        logger.warning("Test fournisseur %s : config invalide : %s", provider.name, error)
        return JSONResponse(
            {"ok": False, "error": "Configuration invalide (voir les logs serveur)."}
        )
    except RequestException as error:
        # Serveur injoignable, timeout, rÃ©ponse HTTP en erreur
        logger.warning("Test fournisseur %s : serveur injoignable : %s", provider.name, error)
        return JSONResponse(
            {"ok": False, "error": "Serveur injoignable (voir les logs serveur)."}
        )
    except Exception:
        # Safety net: nothing must leak to the browser
        logger.exception("Test fournisseur %s : erreur inattendue", provider.name)
        return JSONResponse(
            {"ok": False, "error": "Erreur inattendue (voir les logs serveur)."}
        )

    # 4. The provider answers. It remains to see whether it agrees to generate: we
    #    ping the default model, or failing that the first model it exposes.
    model = provider.default_model or (models[0] if models else None)
    if not model:
        return JSONResponse({
            "ok": True,
            "count": 0,
            "warning": "ConnectÃ©, mais aucun modÃ¨le Ã  tester : crÃ©dit non vÃ©rifiÃ©.",
        })

    try:
        ok, kind, message = ping_generation(provider, model)
    except LLMConfigError as error:
        logger.warning("Ping fournisseur %s : config invalide : %s", provider.name, error)
        return JSONResponse(
            {"ok": False, "error": "Configuration invalide (voir les logs serveur)."}
        )
    except RequestException as error:
        logger.warning("Ping fournisseur %s : serveur injoignable : %s", provider.name, error)
        return JSONResponse(
            {"ok": False, "error": "Serveur injoignable (voir les logs serveur)."}
        )
    except Exception:
        logger.exception("Ping fournisseur %s : erreur inattendue", provider.name)
        return JSONResponse(
            {"ok": False, "error": "Erreur inattendue (voir les logs serveur)."}
        )

    if not ok:
        logger.warning("Ping fournisseur %s (%s) : %s", provider.name, kind, message)
        # A refused key is a configuration problem: the provider's
        # message may quote the key sent, so it stays in the logs.
        # The other cases (credit, rate, model, outage) reveal nothing and
        # are better shown as they are. `kind` lets the browser
        # tell exhausted credit, which is blocking, from a passing rate limit.
        client_error = (
            "ClÃ© d'API refusÃ©e par le fournisseur (voir les logs serveur)."
            if kind == ERROR_AUTH
            else message
        )
        return JSONResponse({"ok": False, "kind": kind, "error": client_error})

    # 5. Full success: the connection answers and the account can generate.
    return JSONResponse({"ok": True, "count": len(models), "model": model})
