"""Management of user roles."""

import os
import re

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlmodel import Session, delete, func, select
from oceens.core.auth import _is_email_allowed  # demo: reaches a private name across packages
from oceens.core.database import SessionDep
from oceens.models import Program, Respondent, Role, Survey, User
from oceens.core.security import check_role, parse_role_scopes, require_roles, VALID_ROLES
from typing import List

router = APIRouter(tags=["API"], prefix="/api")

# Basic validation regex for an email address
_EMAIL_PATTERN = re.compile(r"^[a-zA-Z0-9._-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$")


# PUT request body: the new list of roles to apply
class RoleUpdate(BaseModel):
    roles: List[str]


# POST request body: the email of the user to create
class UserCreate(BaseModel):
    email: str


@router.post("/users")
def create_user(request: Request, body: UserCreate, session: SessionDep):
    """Creates a user from an email, with the 'student' role by default.

    Admins only. Validates the email's format and domain (same rules
    as student enrolment), refuses duplicates.
    """
    # ── Security: admin only ──
    auth_result = require_roles(request, session, ["admin"])
    if auth_result is None:
        return JSONResponse(
            content={"error": "Accès refusé. Rôle Admin requis."}, status_code=403
        )

    # Normalise and validate the email
    email = body.email.strip().casefold()
    allowed_domains = {
        domain.strip().casefold()
        for domain in os.environ.get("ALLOWED_DOMAINS", "epf.fr,epfedu.fr").split(",")
        if domain.strip()
    }
    domain = email.rsplit("@", 1)[-1] if "@" in email else ""
    if not _EMAIL_PATTERN.fullmatch(email) or domain not in allowed_domains:
        return JSONResponse(
            content={"error": "Adresse e-mail invalide ou domaine non autorisé."},
            status_code=422,
        )

    # Refuse if the user already exists
    existing = session.exec(
        select(User).where(func.lower(User.mail) == email)
    ).first()
    if existing:
        return JSONResponse(
            content={"error": "Cet utilisateur existe déjà."}, status_code=409
        )

    # Create the user, then give them the 'student' role
    try:
        user = User(mail=email)
        session.add(user)
        session.flush()  # to get the generated user_id
        session.add(Role(user_id=user.user_id, role="student"))
        session.commit()
    except Exception:
        session.rollback()
        return JSONResponse(
            content={"error": "Impossible de créer cet utilisateur."}, status_code=500
        )

    return {"user_id": user.user_id, "mail": user.mail, "roles": ["student"]}


@router.put("/users/{user_id}/role")
def update_user_role(
    request: Request, user_id: int, body: RoleUpdate, session: SessionDep
):
    """Replaces all of a user's roles (admin only).

    Strategy: we delete all their existing roles, then re-insert the
    new list, after validating each role and its campus scope.
    """
    # ── Security: only an Admin can change roles ──
    auth_result = require_roles(request, session, ["admin"])
    if auth_result is None:
        return JSONResponse(
            content={"error": "Accès refusé. Rôle Admin requis."},
            status_code=403,
        )
    admin,roles = auth_result

    # List of the campuses that actually exist (to validate the scopes)
    valid_campuses = set(
        session.exec(select(Program.campus).distinct()).all()
    )
    # Validate each requested role: known name AND valid campus scope
    for role in body.roles:
        if not _is_valid_role([role]) or not _has_valid_campus_scope(
            role, valid_campuses
        ):
            return JSONResponse(
                content={"detail": f"Rôle invalide : '{role}'"},
                status_code=422,  # 422 = unprocessable data
            )
    # Check that the target user exists
    user = session.get(User, user_id)
    if not user:
        return JSONResponse(
            content={"detail": f"Utilisateur {user_id} introuvable"},
            status_code=409,
        )
    # Delete all of this user's previous roles
    session.exec(delete(Role).where(Role.user_id == user_id))
    session.commit()
    # Re-insert the new roles
    for role in body.roles:
        new_role = Role(user_id=user_id, role=role)
        session.add(new_role)
    session.commit()

    return {"user_id": user.user_id, "mail": user.mail, "roles": body.roles}


def _is_valid_role(roles: List[str]) -> bool:
    """True if the role name is one of the known valid roles."""
    return check_role(roles, list(VALID_ROLES))


def _has_valid_campus_scope(
    role: str, valid_campuses: set[str]
) -> bool:
    """Validates the campus scope of a campus_manager role.

    Other roles always pass (True). For campus_manager, there must be at
    least one campus, and all of them must be campuses that really exist.
    """
    # Only campus_manager has a campus scope to validate
    if role.split(":", 1)[0] != "campus_manager":
        return True

    # The role's campuses must all exist (subset of the valid campuses)
    role_campuses = parse_role_scopes(role)
    return bool(role_campuses) and set(role_campuses) <= valid_campuses
