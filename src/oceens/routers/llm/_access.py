"""Access control shared by the LLM administration screens.

The package's three routers apply exactly the same rule: be
signed in and hold the `admin` role. Factoring it here avoids three
copies that drift apart — the day the rule changes, there is only one place to
change, and no forgotten screen.
"""

from sqlmodel import func, select

from oceens.core.auth import get_current_user
from oceens.models import Role, User


def current_roles(request, session):
    """Returns `(user, roles)`, or `(None, [])` if not authenticated."""
    user = get_current_user(request)
    if not user:
        return None, []

    roles_query = session.exec(
        select(func.group_concat(Role.role))
        .join(User, Role.user_id == User.user_id, isouter=True)
        .where(User.mail == user["email"].casefold())
    ).first()

    return user, roles_query.split(",") if roles_query else ["student"]


def is_admin(request, session):
    """True if the request comes from an authenticated administrator."""
    user, roles = current_roles(request, session)
    return bool(user) and "admin" in roles
