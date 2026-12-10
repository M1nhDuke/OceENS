"""LLM summary cost screens.

Two entries:

- `/backend/llm/costs`: the overall cost, all surveys together, with the
  breakdown per survey and per model (admin);
- `/api/surveys/{id}/cost`: the cost of a single survey, as JSON, called from
  the button on each survey row.

The amounts come from `oceens.services.llm_costs`, which only prices what
it can prove: a summary with no token counter or no known price
is counted as not priceable, never estimated.
"""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from oceens.core.database import SessionDep
from oceens.core.dependencies import templates
from oceens.models import Survey
from oceens.routers.llm._access import current_roles, is_admin
from oceens.services.llm_costs import format_cost, global_cost, survey_cost

backend_router = APIRouter(tags=["Backend"], prefix="/backend")
api_router = APIRouter(tags=["API"], prefix="/api")

# Roles allowed to view a survey's cost: those who can already
# start a generation. The cost is a direct consequence of that action,
# there is no reason to hide it from whoever triggers it.
COST_ROLES = {"admin", "rp", "direction"}


@backend_router.get("/llm/costs", response_class=HTMLResponse)
def backend_costs(request: Request, session: SessionDep):
    """Overall cost of every summary, with the breakdown per survey."""
    if not is_admin(request, session):
        return RedirectResponse(url="/")

    total, per_survey, labels = global_cost(session)

    # The most expensive surveys first: that is the information people
    # come to this page for. Sorting is on the high bound, the one
    # that decides the budget to plan for.
    surveys = sorted(
        (
            {
                "survey_id": survey_id,
                "survey": labels.get(survey_id),
                "report": report,
                "cost_label": format_cost(report["cost_min"], report["cost_max"]),
            }
            for survey_id, report in per_survey.items()
        ),
        key=lambda item: item["report"]["cost_max"],
        reverse=True,
    )

    models = sorted(
        (
            {
                "model": model,
                **entry,
                "cost_label": format_cost(entry["cost_min"], entry["cost_max"]),
            }
            for model, entry in total["models"].items()
        ),
        key=lambda item: item["cost_max"],
        reverse=True,
    )

    return templates.TemplateResponse(request, "backend/llm/costs.html", {
        "request": request,
        "total": total,
        "total_label": format_cost(total["cost_min"], total["cost_max"]),
        "surveys": surveys,
        "models": models,
    })


@api_router.get("/surveys/{survey_id}/cost")
def api_survey_cost(request: Request, survey_id: int, session: SessionDep):
    """Cost of a survey's summaries, as JSON.

    Called by fetch from the survey row's button. Also returns the
    number of summaries that cannot be priced, so the interface can say that
    the total is partial rather than presenting it as complete.
    """
    user, roles = current_roles(request, session)
    if not user:
        return JSONResponse({"ok": False, "error": "Non authentifié."}, status_code=401)
    if not COST_ROLES.intersection(roles):
        return JSONResponse({"ok": False, "error": "Accès refusé."}, status_code=403)

    if not session.get(Survey, survey_id):
        return JSONResponse(
            {"ok": False, "error": "Sondage introuvable."}, status_code=404
        )

    report = survey_cost(session, survey_id)

    return JSONResponse({
        "ok": True,
        "cost_label": format_cost(report["cost_min"], report["cost_max"]),
        "cost_min": report["cost_min"],
        "cost_max": report["cost_max"],
        "input_tokens": report["input_tokens"],
        "output_tokens": report["output_tokens"],
        "summaries_total": report["summaries_total"],
        "summaries_priced": report["summaries_priced"],
        "summaries_unpriced": report["summaries_unpriced"],
        "models": sorted(report["models"].keys()),
    })
