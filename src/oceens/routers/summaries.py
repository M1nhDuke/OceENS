"""Starting and deleting LLM summaries."""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel
from sqlmodel import delete, insert, select
from oceens.core.database import SessionDep
from oceens.models import Answer, Question, Submission, Summary
from oceens.core.dependencies import logger
from oceens.core import check_survey_access_and_status
from oceens.core.security import parse_rprm_formations, require_roles

router = APIRouter(tags=["API"], prefix="/api")


# Request body: the LLM prompt to use for generation
class SummaryRequest(BaseModel):
    prompt_id: int


@router.post("/surveys/{survey_id}/generate-summaries")
def generate_summaries(request: Request, survey_id: int, request_data: SummaryRequest, session: SessionDep):
    """Prepares the LLM summaries queue for a closed survey.

    Does not generate the summaries directly: inserts `Summary` rows with
    http_status=0 (pending). The daemon processes them afterwards.
    Sets the survey to status=2 (generation running) to lock it.
    """
    # ── Security: admin, RP or facilitator ──
    auth_result = require_roles(
        request, session, ["admin", "program_manager", "facilitator"]
    )
    if auth_result is None:
        return JSONResponse(content={"error": "Accès refusé."}, status_code=403)
    user,roles = auth_result

    # Programmes allowed for this user (RP scope)
    allowed_programs = []
    for role in roles:
        if role.startswith("program_manager"):
            allowed_programs.extend(parse_rprm_formations(role))

    # Check access to the survey + scope
    survey, error_or_warning, _, _ = check_survey_access_and_status(
        session, survey_id, roles, allowed_programs
    )
    if not survey:
        return JSONResponse(
            content={"error": error_or_warning["error"]},
            status_code=error_or_warning["status_code"],
        )
    # status 2 = generation already running → refuse
    if survey.status == 2:
        return JSONResponse(
            content={"error": "Le sondage est déjà en cours de génération."},
            status_code=409,
        )
    # status 0 = closed (required); any other value = not ready
    if survey.status != 0:
        return JSONResponse(
            content={"error": "Le sondage n'est pas fermé."},
            status_code=409,
        )

    logger.info("GENERATE")


    try:
        prompt_id = request_data.prompt_id

        # Lock the survey as "generation running"
        survey.status=2
        session.add(survey)

        # Get the distinct (module, teacher, question) combinations
        # for which there are open answers (free text) to summarise
        answers = session.exec(select(Answer.module_id,Answer.teacher,Answer.question_id)
                .join(Submission,Submission.submission_id==Answer.submission_id)
                .join(Question,Question.question_id==Answer.question_id)
                .where(Submission.survey_id == survey_id, Question.question_type=="Question_ouverte")
                .group_by(Answer.question_id,Answer.module_id,Answer.teacher)
                ).all()

        # No free text → nothing to summarise, cancel
        if not answers:
            session.rollback()
            return JSONResponse(
                content={"error": "Aucune réponse dans ce sondage"},
                status_code=409,
            )


        # Build one Summary row per combination, pending (http_status=0)
        rows_to_insert = [{"survey_id":survey_id, "module_id":a[0], "teacher":a[1], "question_id":a[2], "prompt_id":prompt_id, "http_status":0, "summary_text":None, "metadata_text":None} for a in answers]
        logger.info("Résumés à insérer : %s", rows_to_insert)

        # Bulk insert into the summaries queue
        session.exec(insert(Summary),params=rows_to_insert)
        session.commit()
    except Exception as e:
        # On error, roll everything back so the survey is not left locked
        session.rollback()
        return JSONResponse(
            content={"error": f"Impossible d'ajouter ces résumés. ({e})"},
            status_code=409,
        )

    return JSONResponse(content={"message":"everything's fine !"}, status_code=200)


@router.post("/surveys/{survey_id}/destroy-summaries")
def destroy_summaries(request: Request, survey_id: int, session: SessionDep):
    """Deletes every summary of a survey and reopens it (status=0).

    The reverse of generate-summaries: empties the `Summary` queue for this
    survey and sets its status back to closed.
    """
    # ── Security: admin, RP or facilitator ──
    auth_result = require_roles(
        request, session, ["admin", "program_manager", "facilitator"]
    )
    if auth_result is None:
        return JSONResponse(content={"error": "Accès refusé."}, status_code=403)
    user,roles = auth_result

    # Allowed programmes (RP scope)
    allowed_programs = []
    for role in roles:
        if role.startswith("program_manager"):
            allowed_programs.extend(parse_rprm_formations(role))

    # Check access to the survey + scope
    survey, error_or_warning, _, _ = check_survey_access_and_status(
        session, survey_id, roles, allowed_programs
    )
    if not survey:
        return JSONResponse(
            content={"error": error_or_warning["error"]},
            status_code=error_or_warning["status_code"],
        )

    logger.info("DESTROY")

    try:
        # Put the survey back to the closed state
        survey.status=0
        session.add(survey)

        # Delete every summary of this survey
        session.exec(delete(Summary)
                .where(Summary.survey_id == survey_id)
                )
        session.commit()
    except Exception as e:
        session.rollback()
        return JSONResponse(
            content={"error": f"Impossible de retirer ces résumés. ({e})"},
            status_code=500,
        )

    # Redirect to the original page (referer without any parameters)
    return RedirectResponse(
        url=request.headers.get("referer","/").split('?')[0], # Referer without any parameters
        status_code=303,
    )
