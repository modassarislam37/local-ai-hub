"""Accounts: first-run setup, login/logout, and account management."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from hub.auth import service as auth
from hub.core.audit import audit
from hub.database.models import User
from hub.database.session import get_db

router = APIRouter(prefix="/api/auth", tags=["auth"])


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=500)
    display_name: str = Field(default="", max_length=100)


class NewUser(Credentials):
    is_admin: bool = False


class PasswordChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    current_password: str = Field(max_length=500)
    new_password: str = Field(max_length=500)


def current_user(request: Request) -> User | None:
    """The logged-in user, or None while no account exists yet (setup mode)."""
    return getattr(request.state, "user", None)


def require_admin(request: Request) -> User | None:
    u = current_user(request)
    if u is not None and not u.is_admin:
        raise HTTPException(403, "Only an admin account can do this.")
    return u


def _set_cookie(response: Response, token: str) -> None:
    response.set_cookie(auth.COOKIE, token, max_age=auth.SESSION_DAYS * 86400, httponly=True,
                        samesite="strict", path="/")


@router.get("/status")
def status(request: Request, db: Session = Depends(get_db)):
    user = auth.session_user(db, request.cookies.get(auth.COOKIE))
    return {"setup_required": not auth.auth_enabled(db), "authenticated": user is not None,
            "user": auth.user_dict(user) if user else None}


@router.post("/setup", status_code=201)
def setup(body: Credentials, response: Response, db: Session = Depends(get_db)):
    """Create the first (owner/admin) account. Only allowed while no account exists."""
    if auth.auth_enabled(db):
        raise HTTPException(409, "Setup is already complete. Log in instead.")
    try:
        u = auth.create_user(db, body.username, body.password, body.display_name, is_admin=True)
    except auth.AuthError as exc:
        raise HTTPException(422, str(exc)) from exc
    token = auth.create_session(db, u)
    db.commit()
    _set_cookie(response, token)
    audit("security", "account_created", f"owner account '{u.username}' created; login is now required",
          level="warning", actor=u.username)
    return {"user": auth.user_dict(u)}


@router.post("/login")
def login(body: Credentials, response: Response, db: Session = Depends(get_db)):
    try:
        u = auth.authenticate(db, body.username, body.password)
    except auth.AuthError as exc:
        db.commit()
        audit("security", "login_failed", f"failed login for '{body.username[:64]}'", level="warning")
        raise HTTPException(401, str(exc)) from exc
    token = auth.create_session(db, u)
    db.commit()
    _set_cookie(response, token)
    audit("security", "login", f"'{u.username}' logged in", actor=u.username)
    return {"user": auth.user_dict(u)}


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    auth.end_session(db, request.cookies.get(auth.COOKIE))
    db.commit()
    response.delete_cookie(auth.COOKIE, path="/")


@router.post("/password", status_code=204)
def change_password(body: PasswordChange, request: Request, response: Response, db: Session = Depends(get_db)):
    u = auth.session_user(db, request.cookies.get(auth.COOKIE))
    if u is None:
        raise HTTPException(401, "Not logged in.")
    if not auth.verify_password(body.current_password, u.password_hash):
        raise HTTPException(403, "Current password is wrong.")
    try:
        auth.validate_credentials(u.username, body.new_password)
    except auth.AuthError as exc:
        raise HTTPException(422, str(exc)) from exc
    u.password_hash = auth.hash_password(body.new_password)
    auth.end_all_sessions(db, u.id)
    token = auth.create_session(db, u)
    db.commit()
    _set_cookie(response, token)
    audit("security", "password_changed", f"'{u.username}' changed their password", actor=u.username)


# --------------------------------------------------------------------------- account management
@router.get("/users")
def list_users(_: User | None = Depends(require_admin), db: Session = Depends(get_db)):
    return [auth.user_dict(u) for u in db.scalars(select(User).order_by(User.id))]


@router.post("/users", status_code=201)
def add_user(body: NewUser, admin: User | None = Depends(require_admin), db: Session = Depends(get_db)):
    if admin is None:
        raise HTTPException(409, "Create the owner account first.")
    try:
        u = auth.create_user(db, body.username, body.password, body.display_name, is_admin=body.is_admin)
    except auth.AuthError as exc:
        raise HTTPException(422, str(exc)) from exc
    db.commit()
    audit("security", "account_created", f"account '{u.username}' created by '{admin.username}'",
          level="warning", actor=admin.username)
    return auth.user_dict(u)


@router.delete("/users/{user_id}", status_code=204)
def remove_user(user_id: int, admin: User | None = Depends(require_admin), db: Session = Depends(get_db)):
    u = db.get(User, user_id)
    if u is None:
        raise HTTPException(404, "account not found")
    if admin is not None and u.id == admin.id:
        raise HTTPException(409, "You cannot delete your own account.")
    db.delete(u)
    db.commit()
    audit("security", "account_deleted", f"account '{u.username}' deleted", level="warning",
          actor=admin.username if admin else "system")
