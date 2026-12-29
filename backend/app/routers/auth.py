from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from ..deps import repo
from ..services.auth import (ROLES, audit, authenticate, create_token, current_user, hash_password, public_user,
                             require)
from ..services.utils import now_iso

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginBody(BaseModel):
    username: str
    password: str


class UserCreate(BaseModel):
    username: str
    password: str
    role: str = "analyst"
    full_name: str | None = None


@router.post("/login")
async def login(request: Request) -> dict[str, Any]:
    """Accepts JSON {username, password} or OAuth2 form fields."""
    if request.headers.get("content-type", "").startswith("application/json"):
        body = LoginBody(**(await request.json()))
    else:
        form = await request.form()
        body = LoginBody(username=str(form.get("username", "")), password=str(form.get("password", "")))
    user = authenticate(body.username, body.password)
    if not user:
        audit({"username": body.username, "role": None}, "auth.login_failed", body.username)
        raise HTTPException(401, "Invalid username or password")
    token, expires = create_token(user)
    audit(user, "auth.login", user["username"])
    return {"access_token": token, "token_type": "bearer", "expires_in": expires, "user": public_user(user)}


@router.get("/me")
def me(user=Depends(current_user)) -> dict[str, Any]:
    return public_user(user)


@router.get("/users")
def list_users(r=Depends(repo), _=Depends(require("users:manage"))) -> list[dict[str, Any]]:
    return [public_user(u) for u in r.search("users", limit=500)[0]]


@router.post("/users")
def create_user(body: UserCreate, r=Depends(repo), admin=Depends(require("users:manage"))) -> dict[str, Any]:
    if body.role not in ROLES:
        raise HTTPException(400, f"role must be one of {ROLES}")
    if r.get("users", body.username):
        raise HTTPException(409, "User already exists")
    doc = {"id": body.username, "username": body.username, "role": body.role, "active": True,
           "full_name": body.full_name or body.username, "password_hash": hash_password(body.password),
           "timestamp": now_iso()}
    r.index("users", doc)
    audit(admin, "user.create", body.username, {"role": body.role})
    return public_user(doc)
