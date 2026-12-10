"""Administration of the LLM prompts."""

from typing import Optional
from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlmodel import delete, func, select
from oceens.core.auth import get_current_user
from oceens.core.database import SessionDep
from oceens.models import LLMProvider, Prompt, Role, Summary, Survey, User
from oceens.core.dependencies import templates

# Two routers: /api for mutations (form/fetch), /backend for pages
api_router = APIRouter(tags=["API"], prefix="/api")
backend_router = APIRouter(tags=["Backend"], prefix="/backend")

# NB: each route below repeats the same admin access check:
#   1. get_current_user → signed in?
#   2. group_concat of the roles → is the user "admin"?
#   3. otherwise redirect to the home page.


# ┌─ Pages: Prompt management (admin only) ─────────────────────────────┐
@backend_router.get("/prompts", response_class=HTMLResponse)
def backend_prompts(request: Request, session: SessionDep):
    """Page listing every prompt + the surveys that use them."""
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/")

    # Get the concatenated roles (see the note above)
    roles_query = session.exec(
        select(func.group_concat(Role.role))
        .join(User, Role.user_id == User.user_id, isouter=True)
        .where(User.mail == user["email"].casefold())
    ).first()
    roles = roles_query.split(",") if roles_query else ["student"]

    if "admin" not in roles:
        return RedirectResponse(url="/")

    prompts = session.exec(select(Prompt).order_by(Prompt.prompt_id)).all()

    # For each prompt, list of the distinct surveys that have summaries using this prompt
    # (used to show where the prompt is used and to block editing it)
    prompt_surveys: dict = {}
    if prompts:
        rows = session.exec(
            select(Summary.prompt_id, Survey.program, Survey.school_year, Survey.semester)
            .join(Survey, Summary.survey_id == Survey.survey_id)
            .where(Summary.prompt_id.in_([p.prompt_id for p in prompts]))
            .distinct()
        ).all()
        for row in rows:
            pid = row[0]
            if pid not in prompt_surveys:
                prompt_surveys[pid] = []
            prompt_surveys[pid].append({
                "program": row[1],
                "school_year": row[2],
                "semester": row[3],
            })

    return templates.TemplateResponse(
        request=request,
        name="backend/prompts.html",
        context={
            "user": user,
            "prompts": prompts,
            "prompt_surveys": prompt_surveys,
            "success": request.query_params.get("success"),
            "error": request.query_params.get("error"),
        },
    )


@backend_router.get("/prompts/new", response_class=HTMLResponse)
def backend_prompt_new(request: Request, session: SessionDep):
    """Shows the prompt creation form (prompt=None)."""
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

    # Active providers offered in the form's <select>
    providers = session.exec(
        select(LLMProvider)
        .where(LLMProvider.is_active == True)
        .order_by(LLMProvider.name)
    ).all()

    return templates.TemplateResponse(
        request=request,
        name="backend/prompt_form.html",
        context={"user": user, "prompt": None, "providers": providers},
    )


@backend_router.get("/prompts/{prompt_id}/edit", response_class=HTMLResponse)
def backend_prompt_edit(request: Request, prompt_id: int, session: SessionDep):
    """Shows a prompt's edit form, unless it is already in use.

    A prompt referenced by existing summaries is locked: changing
    it would change the meaning of the summaries already generated.
    """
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

    prompt = session.get(Prompt, prompt_id)
    if not prompt:
        return RedirectResponse(url="/backend/prompts?error=Prompt+introuvable.", status_code=303)

    # Lock: refuse editing if at least one summary uses this prompt
    in_use = session.exec(
        select(Summary).where(Summary.prompt_id == prompt_id).limit(1)
    ).first()
    if in_use:
        return RedirectResponse(
            url="/backend/prompts?error=Ce+prompt+est+utilisé+par+des+synthèses+existantes+et+ne+peut+pas+être+modifié.",
            status_code=303,
        )

    # Active providers offered in the form's <select>
    providers = session.exec(
        select(LLMProvider)
        .where(LLMProvider.is_active == True)
        .order_by(LLMProvider.name)
    ).all()

    return templates.TemplateResponse(
        request=request,
        name="backend/prompt_form.html",
        context={"user": user, "prompt": prompt, "providers": providers},
    )

# └────────────────────────────────────────────────────────────────────┘


def _parse_provider_id(raw: Optional[str]) -> Optional[int]:
    """Converts the provider <select>'s value into an int or None.

    The form sends "" for the "Default" option: it is translated into
    None (falls back to the default provider on the daemon side).
    """
    if not raw or not raw.strip():
        return None
    try:
        return int(raw)
    except ValueError:
        return None


# ┌─ API : CRUD Prompts via formulaires HTML (admin only) ──────────────┐
@api_router.post("/prompts")
def create_prompt(
    request: Request,
    session: SessionDep,
    description: Optional[str] = Form(None),
    model: Optional[str] = Form(None),
    prompt_text: Optional[str] = Form(None),
    provider_id: Optional[str] = Form(None),
):
    """Creates a prompt from the form, then redirects to the list."""
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/", status_code=303)

    roles_query = session.exec(
        select(func.group_concat(Role.role))
        .join(User, Role.user_id == User.user_id, isouter=True)
        .where(User.mail == user["email"].casefold())
    ).first()
    roles = roles_query.split(",") if roles_query else ["student"]

    if "admin" not in roles:
        return RedirectResponse(url="/", status_code=303)

    prompt = Prompt(
        description=description or None,
        model=model or None,
        prompt_text=prompt_text or None,
        provider_id=_parse_provider_id(provider_id),
    )
    try:
        session.add(prompt)
        session.commit()
    except Exception as e:
        session.rollback()
        return RedirectResponse(
            url=f"/backend/prompts/new?error=Erreur+lors+de+la+création.",
            status_code=303,
        )

    return RedirectResponse(url="/backend/prompts?success=Prompt+créé.", status_code=303)


@api_router.put("/prompts/{prompt_id}")
def update_prompt(
    request: Request,
    prompt_id: int,
    session: SessionDep,
    description: Optional[str] = Form(None),
    model: Optional[str] = Form(None),
    prompt_text: Optional[str] = Form(None),
    provider_id: Optional[str] = Form(None),
):
    """Updates a prompt, unless a summary already references it (409)."""
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/", status_code=303)

    roles_query = session.exec(
        select(func.group_concat(Role.role))
        .join(User, Role.user_id == User.user_id, isouter=True)
        .where(User.mail == user["email"].casefold())
    ).first()
    roles = roles_query.split(",") if roles_query else ["student"]

    if "admin" not in roles:
        return RedirectResponse(url="/", status_code=303)

    prompt = session.get(Prompt, prompt_id)
    if not prompt:
        return RedirectResponse(
            url="/backend/prompts?error=Prompt+introuvable.", status_code=303
        )


    in_use = session.exec(
        select(Summary).where(Summary.prompt_id == prompt_id).limit(1)
    ).first()

    if in_use:
        return RedirectResponse(
            url="/backend/prompts?error=Ce+prompt+est+utilisé+par+des+synthèses+existantes+et+ne+peut+pas+être+modifié.",
            status_code=409,
        )

    prompt.description = description or None
    prompt.model = model or None
    prompt.prompt_text = prompt_text or None
    prompt.provider_id = _parse_provider_id(provider_id)

    try:
        session.add(prompt)
        session.commit()
    except Exception as e:
        session.rollback()
        return RedirectResponse(
            url=f"/backend/prompts/{prompt_id}/edit?error=Erreur+lors+de+la+mise+à+jour.",
            status_code=303,
        )

    return RedirectResponse(url="/backend/prompts?success=Prompt+modifié.", status_code=303)


@api_router.delete("/prompts/{prompt_id}")
def delete_prompt(request: Request, prompt_id: int, session: SessionDep):
    """Deletes a prompt, unless a summary references it (409)."""
    user = get_current_user(request)
    if not user:
        return JSONResponse({"error": "Non authentifié."}, status_code=401)

    roles_query = session.exec(
        select(func.group_concat(Role.role))
        .join(User, Role.user_id == User.user_id, isouter=True)
        .where(User.mail == user["email"].casefold())
    ).first()
    roles = roles_query.split(",") if roles_query else ["student"]

    if "admin" not in roles:
        return JSONResponse({"error": "Accès refusé."}, status_code=403)

    prompt = session.get(Prompt, prompt_id)
    if not prompt:
        return JSONResponse({"error": "Prompt introuvable."}, status_code=404)

    in_use = session.exec(
        select(Summary).where(Summary.prompt_id == prompt_id).limit(1)
    ).first()
    if in_use:
        return JSONResponse(
            {"error": "Ce prompt est utilisé par des synthèses existantes et ne peut pas être supprimé."},
            status_code=409,
        )

    try:
        session.delete(prompt)
        session.commit()
    except Exception:
        session.rollback()
        return JSONResponse({"error": "Erreur lors de la suppression."}, status_code=500)

    return JSONResponse({"ok": True})

# └────────────────────────────────────────────────────────────────────┘
