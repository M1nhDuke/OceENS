"""Helpers metier partages : navigation, statistiques, filtres, tri."""

import json
import re
import unicodedata

from typing import Dict, List, Optional
from fastapi.responses import JSONResponse
from sqlmodel import Session, delete, func, select
from oceens.models import Answer, Module, Respondent, Role, Stat, StatValue, Submission, Summary, Survey, User


DASHBOARD_NAVIGATION = (
    {
        "role": "facilitator",
        "slug": "facilitator",
        "label": "Animateur",
    },
    {
        "role": "program_manager",
        "slug": "program-manager",
        "label": "RP-RM",
    },
    {
        "role": "campus_manager",
        "slug": "campus-manager",
        "label": "Direction de campus",
    },
    {
        "role": "admin",
        "slug": "admin",
        "label": "Administrateur",
    },
    {
        "role": "student",
        "slug": "student",
        "label": "Étudiant",
    },
)


def get_dashboard_navigation(
    roles: list[str], current_dashboard: str
) -> list[dict[str, str]]:
    """Returns the other dashboards reachable with the given roles."""
    role_names = {role.split(":", 1)[0] for role in roles}

    if "admin" in role_names:
        available_roles = {
            "facilitator",
            "program_manager",
            "admin",
            "student",
        }
        if "campus_manager" in role_names:
            available_roles.add("campus_manager")
    else:
        available_roles = role_names & {
            "facilitator",
            "program_manager",
            "campus_manager",
        }

    return [
        {
            "url": f"/dashboard/{dashboard['slug']}",
            "label": dashboard["label"],
        }
        for dashboard in DASHBOARD_NAVIGATION
        if dashboard["role"] in available_roles
        and dashboard["slug"] != current_dashboard
    ]


def build_survey_prefill(survey: Survey, modules: list[Module]) -> dict:
    """Builds the form's editable data from an existing survey."""
    ues_by_name: Dict[str, dict] = {}
    next_module_id = 1

    for module in modules:
        ue_name = module.ue or "Sans UE"
        if ue_name not in ues_by_name:
            ues_by_name[ue_name] = {
                "id": len(ues_by_name) + 1,
                "name": ue_name,
                "_open": True,
                "modules": [],
            }

        teachers = [
            teacher.strip()
            for teacher in (module.teacher or "").split(",")
            if teacher.strip()
        ]
        ues_by_name[ue_name]["modules"].append(
            {
                "id": next_module_id,
                "name": module.name or "Module",
                "one_teacher_in_list": bool(module.one_teacher_in_list),
                "teachers": teachers,
            }
        )
        next_module_id += 1

    return {
        "source_survey_id": survey.survey_id,
        "template_id": survey.template_id,
        "program": survey.program,
        "semester": survey.semester,
        "school_year": survey.school_year,
        "ues": list(ues_by_name.values()),
    }


# Privileged roles: a user who holds one is never considered
# a plain student, so never deleted by the orphan cleanup.
PRIVILEGED_ROLES = ("admin", "program_manager", "facilitator", "campus_manager")


def _delete_orphan_students(session: Session, user_ids: set[int]) -> None:
    """Deletes the students left orphaned after a survey is removed.

    A user in `user_ids` is deleted if they meet ALL these conditions:
    - they are no longer a respondent of any other survey;
    - they have no privileged role (admin, RP, facilitator, campus manager).

    This safeguard avoids erasing a teacher/manager who also
    answered a survey. Their `roles` rows (e.g. "student") are deleted
    before the user, to respect the foreign key.
    """
    for user_id in user_ids:
        # Still attached to another survey? → keep
        still_respondent = session.exec(
            select(Respondent.user_id)
            .where(Respondent.user_id == user_id)
            .limit(1)
        ).first()
        if still_respondent:
            continue

        # Holds a privileged role? → keep
        roles = session.exec(
            select(Role.role).where(Role.user_id == user_id)
        ).all()
        if any(role.split(":", 1)[0] in PRIVILEGED_ROLES for role in roles):
            continue

        # Orphan student: delete their roles if any, then the user
        session.exec(delete(Role).where(Role.user_id == user_id))
        user = session.get(User, user_id)
        if user:
            session.delete(user)


def delete_survey_with_relations(session: Session, survey_id: int) -> None:
    """Deletes the survey's own data without deleting its shared template.

    Also cleans up the students left orphaned (no longer attached to any other
    survey) — see `_delete_orphan_students`.
    """
    submission_ids = select(Submission.submission_id).where(
        Submission.survey_id == survey_id
    )

    # Answers reference submissions and modules: they must
    # therefore be deleted before those two tables.
    try:
        # Remember the invited students BEFORE detaching them from the survey,
        # so that the ones left orphaned can be found afterwards.
        respondent_user_ids = set(
            session.exec(
                select(Respondent.user_id).where(Respondent.survey_id == survey_id)
            ).all()
        )

        session.exec(delete(Answer).where(Answer.submission_id.in_(submission_ids)))
        session.exec(delete(Respondent).where(Respondent.survey_id == survey_id))
        session.exec(delete(Summary).where(Summary.survey_id == survey_id))
        session.exec(delete(Module).where(Module.survey_id == survey_id))
        session.exec(delete(Submission).where(Submission.survey_id == survey_id))
        session.exec(delete(Survey).where(Survey.survey_id == survey_id))

        # Bonus: clean up the students no longer attached to any survey
        _delete_orphan_students(session, respondent_user_ids)

        session.commit()

    except Exception as e:
            session.rollback()
            return JSONResponse(
                content={"error": "Impossible de retirer ce sondage. ({e})"},
                status_code=500,
            )


def _get_color(color_scale:dict,score:float):
    """Returns the colour for a score according to a threshold scale.

    color_scale maps a threshold (max) → colour. We return the colour of the
    first threshold the score does not exceed. None if no threshold fits.
    """
    color = None
    for threshold in color_scale:
        if (score <= float(threshold)):
            return color_scale[threshold]

    return color


def get_stats_by_survey(session: Session, surveys: List) -> Dict[int, Dict]:
    """Returns the stats computed per survey (closed surveys only).

    Open surveys have no StatValue yet; they are ignored. For
    each closed survey, StatValue is joined to Stat to enrich each value
    with its display metadata (colour, label, suffix...).
    """
    if not surveys:
        return {}
    
    stats_by_survey={}
    
    for survey in surveys:
        if survey["is_closed"]: #Not open
            stats_by_survey[survey["survey_id"]] = {sv[0].name:{'value':sv[0].value,'color':_get_color(json.loads(sv[1].color_scale),sv[0].value),'short':sv[1].short,'label':sv[1].label,'suffix':sv[1].suffix,'show_explicit_positive':sv[1].show_explicit_positive} for sv in session.exec(select(StatValue,Stat).join(Stat,Stat.name==StatValue.name).where(StatValue.survey_id==survey["survey_id"])).all()}
    return stats_by_survey


def get_avg_stats(session: Session, surveys: List) -> Dict[str, Dict]:
    """Average, for each existing stat, of its value over the closed surveys
    among those given (same surveys as get_stats_by_survey: open
    surveys have no StatValue yet)."""
    closed_survey_ids = [s["survey_id"] for s in surveys if s["is_closed"]]
    if not closed_survey_ids:
        return {}

    rows = session.exec(
        select(Stat, func.avg(StatValue.value), func.count(StatValue.value))
        .join(StatValue, Stat.name == StatValue.name)
        .where(StatValue.survey_id.in_(closed_survey_ids))
        .group_by(Stat.name)
    ).all()

    avg_stats = {}
    for stat, avg_value, count in rows:
        if avg_value is None or not count:
            continue
        avg_stats[stat.name] = {
            "value": avg_value,
            "color": _get_color(json.loads(stat.color_scale), avg_value),
            "short": stat.short,
            "label": stat.label,
            "suffix": stat.suffix,
            "show_explicit_positive": stat.show_explicit_positive,
            "surveys_count": count,
        }
    return avg_stats


def filter_surveys(
    surveys: List[dict],
    school_year: Optional[str],
    semester: Optional[str],
    program: Optional[str] = None,
) -> List[dict]:
    """Filters a list of surveys already scoped by role, on school year,
    semester and/or programme (empty value = no filter on that field)."""
    filtered = surveys
    if school_year:
        filtered = [s for s in filtered if s["school_year"] == school_year]
    if semester:
        filtered = [s for s in filtered if s["semester"] == semester]
    if program:
        filtered = [s for s in filtered if s["program"] == program]
    return filtered


def parse_name(full_name: Optional[str], fallback_id: int) -> Dict[str, Optional[str]]:
    """Splits a full name into first name / last name.

    The first word is the first name, the rest the last name. Returns a dict with a fallback
    id if the name is empty.
    """
    if not full_name:
        return {"id": fallback_id, "firstname": None, "name": None}
    parts = full_name.strip().split()
    if len(parts) == 1:
        return {"id": fallback_id, "firstname": parts[0], "name": ""}
    return {"id": fallback_id, "firstname": parts[0], "name": " ".join(parts[1:])}


def teacher_sort_key(name: str) -> str:
    """Sort key for a teacher's name, ignoring case and accents.

    Normalises by removing accents (NFD + stripping diacritics) and
    collapsing spaces, so that "Éric" and "eric" sort to the same place.
    """
    normalized = unicodedata.normalize("NFD", name.casefold())
    without_accents = "".join(
        char for char in normalized if unicodedata.category(char) != "Mn"
    )
    return re.sub(r"\s+", " ", without_accents).strip()


# ┌─ Lifecycle management (lifespan) ─────────────────────────────────────┐
