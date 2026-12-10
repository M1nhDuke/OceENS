"""Authentication, roles and scopes.

Authentication alone authorises no business action: these helpers are
the mandatory gateway for every server-side access check.
"""

from typing import List
from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from sqlmodel import Session, func, select
from oceens.core.auth import get_current_user
from oceens.core.database import SessionDep
from oceens.models import Program, Respondent, Role, Survey, User
from oceens.core.dependencies import logger


# Set of valid roles the application recognises
VALID_ROLES = {
    "admin",
    "student",
    "program_manager",
    "facilitator",
    "campus_manager",
}


def check_role(roles: list[str], allowed_roles: list[str]):
    """True if at least one of the user's roles is among the allowed roles.

    Roles may carry a scope after `:` (e.g. "program_manager:INFO").
    Only the part BEFORE the `:` (the role name) is compared, not the scope.
    """
    logger.info("CHECK %s %s", roles, allowed_roles)
    for role_and_program in roles:
        # Isolate the role name by removing the optional scope (after ":")
        if ":" in role_and_program:
            role = role_and_program.split(":")[0]
        else:
            role = role_and_program
        # As soon as one role matches, access is granted
        if role in allowed_roles:
            return True
    return False


def require_roles(
    request: Request, session: SessionDep, allowed_roles: list[str]
) -> dict | None:
    """
    Checks that the signed-in user has an allowed role.

    Logic:
    1. Gets the user via get_current_user()
    2. If not signed in → returns None
    3. Checks whether the user's role matches one of the allowed roles
       - "admin" → exact match with "admin"
       - "program_manager" → matches if the role starts with "program_manager" (covers "program_manager:MDE_P2027")
       - "student" → exact match with "student"
    4. If the role does not match → returns None
    5. If the role matches → returns the user dict

    Args:
        request: the FastAPI Request object
        allowed_roles: list of allowed roles, e.g. ["admin", "program_manager"]

    Return:
        dict with {"name", "email", "role"} if allowed, None otherwise

    Example:
        auth_result = require_roles(request, session, ["admin", "program_manager"])
        if auth_result is None:
            return RedirectResponse(url="/")
        user,roles = auth_result
    """
    # 1. Is the user signed in?
    user = get_current_user(request)
    if not user:
        return None,None

    # 2. Get all of the user's roles, concatenated into one string
    #    group_concat returns e.g. "admin,program_manager:INFO". Default: student.
    roles_query = session.exec(
        select(func.group_concat(Role.role))
        .join(User, Role.user_id == User.user_id, isouter=True)
        .where(User.mail == user["email"].casefold())
    ).first()
    if roles_query:
        roles = roles_query.split(",")
    else:
        roles = ["student"]

    # 3. Is one of the roles allowed? If so, return (user, roles)
    if check_role(roles, allowed_roles):
        return user,roles

    # No allowed role matches
    return None,None


# ┌─ Fonctions utilitaires ──────────────────────────────────────────────┐


def parse_role_scopes(role: str) -> list[str]:
    """Extracts the (non-empty) scopes stored after a role's name.

    E.g. "program_manager:INFO;GEN" → ["INFO", "GEN"]. The scope is the
    part after ":", split on ";".
    """
    # No ":" → no scope
    if not role or not isinstance(role, str) or ":" not in role:
        return []

    # Split the part after ":" on ";" and trim spaces
    return [
        scope.strip()
        for scope in role.split(":", 1)[1].split(";")
        if scope.strip()
    ]


def get_role_scopes(roles: list[str], role_name: str) -> list[str]:
    """Returns the distinct scopes of a given role, in input order.

    Goes through all of the user's roles, keeps only those whose name
    matches `role_name`, and gathers their scopes without duplicates.
    """
    scopes: list[str] = []
    seen_scopes: set[str] = set()  # to deduplicate while keeping the order

    if not roles:
        return scopes

    for role in roles:
        # Skip roles whose name does not match
        if not isinstance(role, str) or role.split(":", 1)[0] != role_name:
            continue

        # Add each scope not seen yet
        for scope in parse_role_scopes(role):
            if scope not in seen_scopes:
                seen_scopes.add(scope)
                scopes.append(scope)

    return scopes


def get_allowed_campuses(roles: list[str]) -> list[str]:
    """Returns the campuses managed by a campus_manager (their scopes)."""
    return get_role_scopes(roles, "campus_manager")


def get_program_codes_for_campuses(
    session: Session, campuses: list[str]
) -> list[str]:
    """Resolves every programme code belonging to the given campuses."""
    if not campuses:
        return []

    # Every programme whose campus is in the list
    return list(
        session.exec(
            select(Program.code)
            .where(Program.campus.in_(campuses))
            .order_by(Program.code)
        ).all()
    )


def get_campus_manager_program_codes(
    session: Session, roles: list[str]
) -> list[str]:
    """Resolves the programmes reachable through campus_manager roles.

    A campus_manager manages campuses; those campuses are converted into the list
    of programmes attached to them.
    """
    return get_program_codes_for_campuses(session, get_allowed_campuses(roles))


def get_results_program_codes(
    session: Session, roles: list[str]
) -> list[str]:
    """Resolves the programmes whose results can be viewed/exported.

    Combines the programmes of program_manager roles (direct access) and those
    derived from campus_manager roles, deduplicated (dict.fromkeys keeps
    the order).
    """
    program_codes = get_role_scopes(roles, "program_manager")
    program_codes.extend(get_campus_manager_program_codes(session, roles))
    return list(dict.fromkeys(program_codes))


def parse_rprm_formations(role: str) -> list[str]:
    """
    Extracts the list of allowed programmes from an RP-RM role string.

    "program_manager:PROGRAM1;PROGRAM2" → ["PROGRAM1", "PROGRAM2"]
    "program_manager:PROGRAM1"            → ["PROGRAM1"]
    "program_manager"                       → []
    "admin"                       → []
    "admin:PROGRAM1;PROGRAM2" → ["PROGRAM1", "PROGRAM2"]
    "admin:PROGRAM1"            → ["PROGRAM1"]
    """
    return parse_role_scopes(role)


# └────────────────────────────────────────────────────────────────────────┘



# └────────────────────────────────────────────────────────────────────────┘


# ┌─ Pydantic models for incoming data ──────────────────────────────────┐


def can_manage_survey(roles: list[str], survey_program: str | None) -> bool:
    """Checks that an admin or an RPRM of the programme can manage the survey."""
    if "admin" in roles:
        return True

    allowed_programs = {
        program.strip()
        for role in roles
        if role.split(":", 1)[0] == "program_manager" and ":" in role
        for program in role.split(":", 1)[1].split(";")
        if program.strip()
    }
    return survey_program in allowed_programs


def can_duplicate_survey(roles: list[str], survey_program: str | None) -> bool:
    """Checks that an RPRM can duplicate a survey of one of their programmes."""
    if "admin" in roles: # Admin can duplicate any survey
        return True
    
    program_manager_roles = [
        role for role in roles if role.split(":", 1)[0] == "program_manager"
    ]
    if not program_manager_roles:
        return False

    allowed_programs = {
        program
        for role in program_manager_roles
        for program in parse_rprm_formations(role)
    }
    return survey_program in allowed_programs


def role_to_dashboard_slug(roles: List[str]) -> str:
    """
    Converts the role stored in the database into a dashboard route slug.

    "admin"              → "admin"
    "program_manager"              → "program-manager"
    "program_manager:MDE_P2027"    → "program-manager"
    "campus_manager:Paris"         → "campus-manager"
    "facilitator:MDE_P2027"        → "facilitator"
    "student" (or anything else) → "student"
    """
    role_names = {role.split(":", 1)[0] for role in roles}
    if "admin" in role_names:
        return "admin"
    if "campus_manager" in role_names:
        return "campus-manager"
    if "program_manager" in role_names:
        return "program-manager"
    if "facilitator" in role_names:
        return "facilitator"
    return "student"


def get_student_dashboard_redirect(roles: list[str]) -> str | None:
    """Redirects business roles away from the student view, except admins."""
    role_names = {role.split(":", 1)[0] for role in roles}
    if "admin" in role_names:
        return None
    if "campus_manager" in role_names:
        return "/dashboard/campus-manager"
    if "program_manager" in role_names:
        return "/dashboard/program-manager"
    if "facilitator" in role_names:
        return "/dashboard/facilitator"
    return None


def check_survey_access_and_status(
    session: Session,
    survey_id: int,
    roles: list[str],
    allowed_programs: list[str],
):
    """Helper: checks access to a survey and computes its counters.

    Returns a tuple (survey, error_message, nb_invited, nb_respondents).
    On error, survey is None and the 2nd element describes the error.
    """
    # 1. Load the survey; not found → error 409
    survey = session.exec(
        select(Survey).where(Survey.survey_id == survey_id)
    ).first()
    if not survey:
        return (
            None,
            {"error": "Survey introuvable.", "status_code": 409},
            None,
            None,
        )

    # 2. Check the scope: a non-admin can only access their own programmes
    if "admin" not in roles and survey.program not in allowed_programs:
        return (
            None,
            {
                "error": f"Formation '{survey.program}' non autorisée pour votre rôle.",
                "status_code": 403,
            },
            None,
            None,
        )

    # 3. Count the total number of students invited to the survey
    respondents_count = (
        session.exec(
            select(func.count(Respondent.user_id)).where(
                Respondent.survey_id == survey_id,
            )
        ).first()
        or 0
    )
    # 4. Count those who actually answered (submission_date set)
    answers_count = (
        session.exec(
            select(func.count(Respondent.user_id)).where(
                Respondent.survey_id == survey_id,
                Respondent.submission_date
                != None,  # submission_date NOT NULL = has answered
            )
        ).first()
        or 0
    )

    warning_msg = None

    return survey, warning_msg, respondents_count, answers_count
