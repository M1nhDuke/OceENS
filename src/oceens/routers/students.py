"""Enrolling and unenrolling students in a survey."""

import os
import re

from typing import List
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlmodel import delete, func, select, Session
from oceens.core.database import SessionDep
from oceens.models import Respondent, Survey, User
from oceens.core.security import can_manage_survey, require_roles

router = APIRouter(tags=["API"], prefix="/api")


@router.get("/surveys/{survey_id}/students")
def get_survey_students(
    survey_id: int,
    request: Request,
    session: SessionDep,
):
    """Returns the students linked to a survey the user manages."""
    _, error = _get_survey_for_student_management(survey_id, request, session)
    if error:
        return error

    return _get_survey_students_payload(session, survey_id)


class SurveyStudentsAdd(BaseModel):
    emails: List[str]


@router.post("/surveys/{survey_id}/students")
def add_survey_students(
    survey_id: int,
    body: SurveyStudentsAdd,
    request: Request,
    session: SessionDep,
):
    """Adds one or more students to a survey.

    Validates each email (format + allowed domain), creates the missing
    users on the fly, then enrols them as respondents without duplicates.
    """
    # Check that the user can manage this survey's students
    _, error = _get_survey_for_student_management(survey_id, request, session)
    if error:
        return error

    # Allowed email domains (from .env, EPF by default)
    allowed_domains = {
        domain.strip().casefold()
        for domain in os.environ.get(
            "ALLOWED_DOMAINS", "epf.fr,epfedu.fr"
        ).split(",")
        if domain.strip()
    }
    # Regex de validation basique d'une adresse mail
    email_pattern = re.compile(
        r"^[a-zA-Z0-9._-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$"
    )

    # Sort valid / invalid emails (deduplicating the valid ones)
    emails = []
    invalid_emails = []
    for raw_email in body.emails:
        email = raw_email.strip().casefold()
        domain = email.rsplit("@", 1)[-1] if "@" in email else ""
        # Reject if the format is wrong or the domain is not allowed
        if not email_pattern.fullmatch(email) or domain not in allowed_domains:
            if raw_email.strip():
                invalid_emails.append(raw_email.strip())
            continue
        if email not in emails:
            emails.append(email)

    # If at least one email is invalid, the whole batch is rejected (422)
    if invalid_emails:
        return JSONResponse(
            content={
                "error": "Adresse(s) e-mail invalide(s) ou domaine non autorisé : "
                + ", ".join(invalid_emails)
            },
            status_code=422,
        )
    if not emails:
        return JSONResponse(
            content={"error": "Saisissez au moins une adresse e-mail."},
            status_code=400,
        )

    try:
        # Load the users that already exist for these emails
        existing_users = session.exec(
            select(User).where(func.lower(User.mail).in_(emails))
        ).all()
        users_by_mail = {
            user.mail.casefold(): user for user in existing_users if user.mail
        }

        # For each email: reuse the user, or create it if missing
        selected_users = []
        created_users_count = 0
        for email in emails:
            db_user = users_by_mail.get(email)
            if db_user is None:
                db_user = User(mail=email)
                session.add(db_user)
                session.flush()  # flush to get the user_id without committing
                users_by_mail[email] = db_user
                created_users_count += 1
            selected_users.append(db_user)

        # Find the users already enrolled in this survey (to avoid duplicates)
        user_ids = [user.user_id for user in selected_users]
        existing_respondent_ids = set(
            session.exec(
                select(Respondent.user_id).where(
                    Respondent.survey_id == survey_id,
                    Respondent.user_id.in_(user_ids),
                )
            ).all()
        )

        # Enrol only the users who are not respondents yet
        added_count = 0
        for db_user in selected_users:
            if db_user.user_id in existing_respondent_ids:
                continue
            session.add(
                Respondent(
                    survey_id=survey_id,
                    user_id=db_user.user_id,
                    submission_date=None,  # None = has not answered yet
                )
            )
            added_count += 1

        session.commit()
    except Exception:
        session.rollback()
        return JSONResponse(
            content={"error": "Impossible d'ajouter les étudiants au sondage."},
            status_code=500,
        )

    result = _get_survey_students_payload(session, survey_id)
    result.update(
        {
            "message": "Liste des étudiants mise à jour.",
            "added_count": added_count,
            "already_assigned_count": len(emails) - added_count,
            "created_users_count": created_users_count,
        }
    )
    return result


@router.delete("/surveys/{survey_id}/students")
def remove_survey_student(
    survey_id: int,
    email: str,
    request: Request,
    session: SessionDep,
):
    """Removes a student who has not answered the survey yet."""
    _, error = _get_survey_for_student_management(survey_id, request, session)
    if error:
        return error

    normalized_email = email.strip().casefold()
    respondent = session.exec(
        select(Respondent)
        .join(User, User.user_id == Respondent.user_id)
        .where(
            Respondent.survey_id == survey_id,
            func.lower(User.mail) == normalized_email,
        )
    ).first()
    if not respondent:
        return JSONResponse(
            content={"error": "Étudiant non associé à ce sondage."},
            status_code=409,
        )
    if respondent.submission_date is not None:
        return JSONResponse(
            content={
                "error": "Cet étudiant a déjà répondu et ne peut plus être retiré."
            },
            status_code=409,
        )

    try:
        session.delete(respondent)
        session.commit()
    except Exception as e:
        session.rollback()
        return JSONResponse(
            content={"error": "Impossible de retirer cet étudiant du sondage. ({e})"},
            status_code=500,
        )

    result = _get_survey_students_payload(session, survey_id)
    result["message"] = "Étudiant retiré du sondage."
    return result


def _get_survey_for_student_management(
    survey_id: int,
    request: Request,
    session: Session,
):
    """Returns the survey if the user can manage its students."""
    auth_result = require_roles(request, session, ["admin", "program_manager"])
    if auth_result is None:
        return None, JSONResponse(
            content={"error": "Accès refusé."}, status_code=403
        )
    user,roles = auth_result

    survey = session.exec(
        select(Survey).where(Survey.survey_id == survey_id)
    ).first()
    if not survey:
        return None, JSONResponse(
            content={"error": "Sondage introuvable."}, status_code=404
        )

    if not can_manage_survey(roles, survey.program):
        return None, JSONResponse(
            content={"error": "Formation non autorisée pour votre rôle."},
            status_code=403,
        )

    return survey, None


def _get_survey_students_payload(session: Session, survey_id: int) -> dict:
    """Builds the JSON payload of a survey's student list.

    Returns, for each student, their email and whether they answered (has_answered),
    plus the total count.
    """
    rows = session.exec(
        select(User.mail, Respondent.submission_date)
        .join(Respondent, Respondent.user_id == User.user_id)
        .where(Respondent.survey_id == survey_id)
        .order_by(User.mail)
    ).all()

    students = [
        {
            "mail": row[0],
            "has_answered": row[1] is not None,
        }
        for row in rows
        if row[0]
    ]
    return {
        "survey_id": survey_id,
        "count": len(students),
        "students": students,
    }
