"""=============================================================================
Authentication with Microsoft Entra ID (Azure AD)
=============================================================================

This module handles the whole OAuth 2.0 / OpenID Connect flow with Microsoft:

1. /login
   - Builds a Microsoft authentication URL
   - The user is redirected to Microsoft to sign in

2. /auth/callback
   - Microsoft redirects the user back with an authorisation code
   - We exchange that code for an access token
   - We fetch the user's details from Microsoft Graph
   - We store the user in the session

3. /logout
   - Clears the user's session
   - Redirects to Microsoft to sign out cleanly

Typical flow:
User → /login → Microsoft Login → /auth/callback → Dashboard

Development sign-in (`AUTH_MODE=dev`):
No identity provider: `GET /dev/login` shows a page listing the
users by role, and `POST /dev/login` (fields `email`, optional `name`,
`key`) signs in directly as the chosen user.
`/login` redirects to `/dev/login`, `/auth/callback` does not exist and
`/logout` only clears the session. Never use in production.
"""

from sqlmodel import select, func
from oceens.models import (
    User,
    Role,
)
from dotenv import load_dotenv

import hmac
import secrets
import uuid
import requests
import msal
from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from oceens.core.database import SessionDep, get_or_create_user
from oceens.core.dependencies import templates
import logging

import os
import sys
load_dotenv()

logger = logging.getLogger("uvicorn")

# ┌─ Authentication mode ─────────────────────────────────────────────────────┐
# "entra" (default): Microsoft Entra ID; "dev": development sign-in
AUTH_MODE = os.environ.get("AUTH_MODE", "entra").strip().lower() or "entra"
if AUTH_MODE not in ("entra", "dev"):
    logger.critical(f"INVALID AUTH_MODE {AUTH_MODE!r}: expected 'entra' or 'dev'")
    sys.exit(1)

# Optional key required by POST /dev/login (empty = not set)
DEV_LOGIN_KEY = os.environ.get("DEV_LOGIN_KEY") or None
if AUTH_MODE == "dev":
    logger.warning(
        "AUTH_MODE=dev: connexion de développement active, NE PAS UTILISER EN PRODUCTION "
        f"(DEV_LOGIN_KEY {'définie' if DEV_LOGIN_KEY else 'non définie : connexion ouverte'})"
    )
elif DEV_LOGIN_KEY:
    logger.warning("DEV_LOGIN_KEY est ignorée car AUTH_MODE=entra")

# Exposed to every template (dev-mode banner in the shared header)
templates.env.globals["auth_mode"] = AUTH_MODE
templates.env.globals["dev_login_key_set"] = bool(DEV_LOGIN_KEY)
# └───────────────────────────────────────────────────────────────────────────┘

# ┌─ Allowed domains ─────────────────────────────────────────────────────────┐
ALLOWED_DOMAINS = (
    os.environ.get("ALLOWED_DOMAINS")
    or ("epf.fr,epfedu.fr" if AUTH_MODE == "dev" else "")
).split(",")
# Format: "example.com,company.fr" as an environment variable
# Accepts several domains separated by commas
# └───────────────────────────────────────────────────────────────────────────┘


# Only one of the two routers is exposed (`router`, at the bottom of the module)
entra_router = APIRouter()
dev_router = APIRouter()

# ┌─ Configuration Azure Entra ID (variables d'environnement) ──────────────┐
# Ces informations viennent du portail Azure Entra ID
CLIENT_ID = os.environ.get("ENTRA_CLIENT_ID")
# ID unique de l'application dans Azure Entra
CLIENT_SECRET = os.environ.get("ENTRA_CLIENT_SECRET")
# Secret key for authentication (confidential)
TENANT_ID = os.environ.get("ENTRA_TENANT_ID")
if AUTH_MODE == "entra" and (CLIENT_ID == None or CLIENT_SECRET == None or TENANT_ID == None):
    logger.critical("MISSING ENTRA INFO. Please check .env")
    sys.exit(1)
# ID of the "tenant" (organisation) in Azure Entra
AUTHORITY = f"https://login.microsoftonline.com/{TENANT_ID}"
# Base URL for every Microsoft authentication request
REDIRECT_URI = os.environ.get("REDIRECT_URI", "https://localhost/auth/callback")
# URL Microsoft redirects to after authentication
SCOPES = ["User.Read"]
# Permissions requested from the user (basic profile access)
# └───────────────────────────────────────────────────────────────────────────┘

# ┌─ Session key ─────────────────────────────────────────────────────────────┐
# Key that signs the session cookies (empty = not set). Without it, a
# forged cookie would be enough to sign in as anyone.
SECRET_KEY = os.environ.get("SECRET_KEY", "").strip() or None
if SECRET_KEY is None:
    if AUTH_MODE == "entra":
        logger.critical("MISSING SECRET_KEY. Required with AUTH_MODE=entra, please check .env")
        sys.exit(1)
    # Dev mode: random key, sessions do not survive a restart
    SECRET_KEY = secrets.token_urlsafe(32)
    logger.warning("SECRET_KEY non définie : clé de session aléatoire, les sessions seront perdues au redémarrage")
# └───────────────────────────────────────────────────────────────────────────┘

# ┌─ In-memory storage (fallback for local development) ───────────────────────┐
# In production (real SSL certificate), Starlette session cookies work
# fine and these structures are never used.
# In local development (self-signed certificate), sessions are empty,
# so they are stored temporarily in memory as a fallback.
_pending_states: set = set()
# Stockage temporaire des "states" en attente de confirmation
_user_sessions: dict = {}
# Temporary storage of user sessions: session_token → user dict
# └───────────────────────────────────────────────────────────────────────────┘


def _build_msal_app():
    """
    Creates and returns an MSAL (Microsoft Authentication Library) instance

    MSAL handles the whole OAuth 2.0 flow:
    - Building the authentication URL
    - Exchanging the code for a token
    - Storing and refreshing tokens
    """
    return msal.ConfidentialClientApplication(
        CLIENT_ID,
        authority=AUTHORITY,
        client_credential=CLIENT_SECRET,  # Authentification de l'application
    )


def _is_email_allowed(email: str) -> bool:
    """Checks that the email belongs to an allowed domain"""
    if not email:
        return False
    domain = email.split("@")[1].lower()
    return domain in [d.lower().strip() for d in ALLOWED_DOMAINS if d]


# ┌─ Route 1/3 : Initier la connexion ────────────────────────────────────────┐


@entra_router.get("/login")
async def login(request: Request):
    """
    Starts the OAuth 2.0 sign-in flow with Microsoft

    Security mechanism (CSRF protection):
    - Generates a random, unique "state" (UUID)
    - Stores it in the session
    - Sends it to Microsoft
    - Microsoft sends it back unchanged
    - We check that it matches

    Flow:
    1. Generate a random state
    2. Store the state in the session
    3. Build the Microsoft sign-in URL
    4. Redirect the user to Microsoft
    """
    # Generates a unique identifier for this sign-in attempt
    state = str(uuid.uuid4())

    # Stocke le state en session Starlette (fonctionne en production)
    request.session["auth_state"] = state
    # _pending_states.add(state)  # Optionnel : fallback pour dev

    # Construit l'URL de redirection vers Microsoft Login
    auth_url = _build_msal_app().get_authorization_request_url(
        scopes=SCOPES,  # Requested permissions
        state=state,  # CSRF security code
        redirect_uri=REDIRECT_URI,  # Where to come back to after authentication
    )
    return RedirectResponse(auth_url)


# └───────────────────────────────────────────────────────────────────────────┘

# ┌─ Route 2/3: Callback after Microsoft authentication ────────────────────────┐


@entra_router.get("/auth/callback")
async def auth_callback(request: Request):
    """
    Callback endpoint (the route Microsoft redirects the user to after authentication)

    Parameters sent by Microsoft as GET:
    - code: authorisation code (secure, valid for 10 min)
    - state: the state we sent (CSRF check)

    Steps:
    1. Check that the state is correct (CSRF check)
    2. Exchange the code for an access token
    3. Use the token to fetch the user's details
    4. Get the user's role from the database
    5. Store the user in the session
    6. Redirect to the dashboard
    """
    # Gets the state Microsoft sent back
    received_state = request.query_params.get("state")

    # ┌─ CSRF check: the state must match ───────────────────────────────────┐
    # Production case: the Starlette session works, so we use it
    # Development case: self-signed certificate, empty session, so we use memory
    session_state = request.session.get("auth_state")
    if session_state:
        # Production : session disponible
        if received_state != session_state:
            return Response("State invalide - attaque CSRF détectée", status_code=400)
    # In dev, this check is commented out because the session is empty
    # else:
    #     if received_state not in _pending_states:
    #         return Response("State invalide", status_code=400)
    #     _pending_states.discard(received_state)
    # └──────────────────────────────────────────────────────────────────────┘

    # Exchanges the authorisation code for an access token
    # This is a secure server-to-server call (CLIENT_SECRET is sent)
    token_result = _build_msal_app().acquire_token_by_authorization_code(
        code=request.query_params["code"],
        scopes=SCOPES,
        redirect_uri=REDIRECT_URI,
    )

    # Error check: did Microsoft reject the code?
    if "error" in token_result:
        return Response(
            f"Erreur lors de l'authentification : {token_result.get('error_description')}",
            status_code=400,
        )

    # Uses the token to fetch the user's details from Microsoft Graph
    # Microsoft Graph = Microsoft's API for accessing user details
    graph = requests.get(
        "https://graph.microsoft.com/v1.0/me",
        headers={"Authorization": f"Bearer {token_result['access_token']}"},
    ).json()

    # Extracts the email (mail takes priority, falls back to userPrincipalName)
    email = graph.get("mail") or graph.get("userPrincipalName")

    #  Check the email's domain
    if not _is_email_allowed(email):
        return Response(
            f"Accès refusé : domaine non autorisé. Domaines acceptés: {', '.join(ALLOWED_DOMAINS)}",
            status_code=403,
        )

    # Gets this user's role from our database
    # If the user does not exist, it is created with the "student" role
    get_or_create_user(email)

    # Builds the user object from Microsoft's details + our role
    user = {
        "name": graph.get("displayName"),
        "email": email,
    }

    # Stocke l'utilisateur en session Starlette (fonctionne en production)
    request.session["user"] = user

    # Optional: also generates a session token for the dev fallback
    session_token = str(uuid.uuid4())
    _user_sessions[session_token] = user

    # Redirige vers la racine
    response = RedirectResponse(url=f"/")

    # Commented-out code: storing the token in a secure cookie
    # Used only in development with a self-signed certificate
    # response.set_cookie(
    #     key="session_token",
    #     value=session_token,
    #     httponly=True,            # Protected against theft by JavaScript
    #     secure=True,              # Sent over HTTPS only
    #     samesite="none",          # For cross-site requests
    # )
    return response


# └───────────────────────────────────────────────────────────────────────────┘

# ┌─ Helper function: get the current user ─────────────────────────────────────┐


def get_current_user(request: Request) -> dict | None:
    """
    Gets the currently signed-in user

    Fallback mechanism:
    1. First: the Starlette session (works in production)
    2. Otherwise: a manual cookie (fallback for local dev with a self-signed cert)
    3. Otherwise: None (user not signed in)

    Return: dict with {"name", "email", "role"}, or None if not signed in
    """
    # Tries to get the user from the Starlette session
    user = request.session.get("user")
    if user:
        return user

    # Fallback: tries to get it from the cookie and memory (local dev)
    # session_token = request.cookies.get("session_token")
    # if session_token and session_token in _user_sessions:
    #     return _user_sessions[session_token]

    # No session found
    return None


# └───────────────────────────────────────────────────────────────────────────┘




# └───────────────────────────────────────────────────────────────────────────┘

# ┌─ Route 3/3: Sign-out ──────────────────────────────────────────────────────┐


@entra_router.get("/logout")
async def logout(request: Request):
    """
    Signs the user out

    Steps:
    1. Clears the in-memory session (dev fallback)
    2. Clears the Starlette session
    3. Clears the session cookie
    4. Redirects to Microsoft's logout to clean up Microsoft's cookies
    """
    # Clears the in-memory session (dev optimisation)
    session_token = request.cookies.get("session_token")
    if session_token:
        _user_sessions.pop(session_token, None)

    # Clears the Starlette session (removes the stored user)
    request.session.clear()

    # Redirects to Microsoft's logout to sign out there as well
    # Users will be signed out of every Microsoft service
    response = RedirectResponse(
        f"{AUTHORITY}/oauth2/v2.0/logout?post_logout_redirect_uri={REDIRECT_URI.split('/auth')[0]}"
    )
    # Supprime le cookie de session (dev fallback)
    response.delete_cookie("session_token")
    return response


# └───────────────────────────────────────────────────────────────────────────┘

# ┌─ Development sign-in (AUTH_MODE=dev) ──────────────────────────────────────┐


def _name_from_email(email: str) -> str:
    """Builds a display name from the email: bob.leponge@… → "Bob Leponge"."""
    local_part = email.split("@")[0].replace(".", " ").replace("_", " ")
    return " ".join(local_part.split()).title()


@dev_router.get("/login")
async def dev_login_redirect():
    """In dev mode, sign-in goes through /dev/login."""
    return RedirectResponse("/dev/login")


# Display order of the groups; an unknown role is added at the end
_DEV_LOGIN_ROLE_ORDER = ["admin", "program_manager", "campus_manager", "facilitator", "student"]


@dev_router.get("/dev/login", response_class=HTMLResponse)
def dev_login_page(request: Request, session: SessionDep):
    """
    Development sign-in page: choose who to sign in as

    Users are grouped by role name, without scope
    (`program_manager:INFO` → `program_manager`). With no `roles` row, a
    user is listed under `student`; with several roles, they appear
    in each group. Each form posts to `POST /dev/login`.
    """
    rows = session.exec(
        select(User.mail, Role.role)
        .join(Role, Role.user_id == User.user_id, isouter=True)
        .where(User.mail != None)
        .order_by(User.mail)
    ).all()

    groups: dict[str, list[str]] = {}
    for mail, role in rows:
        role_name = role.split(":")[0] if role else "student"
        mails = groups.setdefault(role_name, [])
        if mail not in mails:
            mails.append(mail)

    rank = {role_name: i for i, role_name in enumerate(_DEV_LOGIN_ROLE_ORDER)}
    ordered_groups = sorted(
        groups.items(),
        key=lambda item: (rank.get(item[0], len(rank)), item[0]),
    )
    return templates.TemplateResponse(
        request=request,
        name="dev_login.html",
        context={
            "role_groups": ordered_groups,
            "key_required": bool(DEV_LOGIN_KEY),
            "user": get_current_user(request),
        },
    )


@dev_router.post("/dev/login")
async def dev_login(
    request: Request,
    email: str = Form(...),
    name: str | None = Form(None),
    key: str | None = Form(None),
):
    """
    Signs in directly as the user `email`, with no proof of identity

    Steps:
    1. If DEV_LOGIN_KEY is set, check `key` (constant-time comparison)
    2. Check the email's domain (as in the Entra callback)
    3. Get or create the user (unknown email = new student)
    4. Replace the session with {name, email}, then redirect to the root
    """
    if DEV_LOGIN_KEY and not hmac.compare_digest(
        (key or "").encode(), DEV_LOGIN_KEY.encode()
    ):
        return Response("Clé de connexion de développement invalide", status_code=401)

    email = email.strip()
    if "@" not in email or not _is_email_allowed(email):
        return Response(
            f"Accès refusé : domaine non autorisé. Domaines acceptés: {', '.join(ALLOWED_DOMAINS)}",
            status_code=403,
        )

    get_or_create_user(email)

    # A new sign-in overwrites the session: that is how you switch user
    request.session.clear()
    request.session["user"] = {
        "name": (name or "").strip() or _name_from_email(email),
        "email": email,
    }
    return RedirectResponse(url="/", status_code=303)


@dev_router.get("/logout")
async def dev_logout(request: Request):
    """In dev mode, clears the session without going through Microsoft's sign-out."""
    request.session.clear()
    return RedirectResponse(url="/")


router = dev_router if AUTH_MODE == "dev" else entra_router

# └───────────────────────────────────────────────────────────────────────────┘
