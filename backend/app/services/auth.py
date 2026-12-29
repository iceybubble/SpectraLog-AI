"""Authentication, role-based permissions, evidence access rights and audit trail (MongoDB)."""

import hashlib
import hmac
import os
from datetime import timedelta
from typing import Any

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from ..config import get_settings
from ..storage import get_repository
from .utils import new_id, now_iso, utcnow

ROLE_PERMISSIONS: dict[str, set[str]] = {
    "viewer": {"logs:read", "alerts:read", "dashboard:read", "cases:read"},
    "analyst": {"logs:read", "alerts:read", "dashboard:read", "cases:read", "alerts:write", "cases:write",
                "ingest:write", "evidence:read", "copilot:use", "reports:export"},
    "collector": {"ingest:write"},
    "admin": {"*"},
}
ROLES = tuple(ROLE_PERMISSIONS)
ANONYMOUS = {"username": "anonymous", "role": "admin", "full_name": "Auth disabled"}
COLLECTOR = {"username": "collector", "role": "collector", "full_name": "API-key collector"}

bearer = HTTPBearer(auto_error=False)


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)
    return f"pbkdf2_sha256$200000${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, rounds, salt, digest = stored.split("$")
        calc = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(rounds))
        return hmac.compare_digest(calc.hex(), digest)
    except ValueError:
        return False


def has_permission(user: dict[str, Any], permission: str) -> bool:
    perms = ROLE_PERMISSIONS.get(user.get("role", ""), set())
    return "*" in perms or permission in perms


def public_user(user: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in user.items() if k != "password_hash"}
    out["permissions"] = sorted(ROLE_PERMISSIONS.get(user.get("role", ""), set()))
    return out


def check_auth_settings() -> None:
    """Refuse to run with published defaults once authentication is turned on."""
    s = get_settings()
    if not s.auth_enabled:
        return
    defaults = type(s).model_fields
    weak = [name for name in ("jwt_secret", "admin_password", "analyst_password", "viewer_password")
            if getattr(s, name) == defaults[name].default]
    if weak:
        raise RuntimeError("SPECTRALOG_AUTH_ENABLED=true requires non-default values for: "
                           + ", ".join(f"SPECTRALOG_{n.upper()}" for n in weak))
    repo = get_repository()
    for username, password in (("admin", defaults["admin_password"].default),
                               ("analyst", defaults["analyst_password"].default),
                               ("viewer", defaults["viewer_password"].default)):
        user = repo.get("users", username)
        if user and verify_password(password, user.get("password_hash", "")):
            new = getattr(s, f"{username}_password")
            repo.update("users", username, {"password_hash": hash_password(new)})


def ensure_default_users() -> None:
    s = get_settings()
    repo = get_repository()
    for username, role, password in (("admin", "admin", s.admin_password), ("analyst", "analyst", s.analyst_password),
                                     ("viewer", "viewer", s.viewer_password)):
        if not repo.get("users", username):
            repo.index("users", {"id": username, "username": username, "role": role, "full_name": username.title(),
                                 "password_hash": hash_password(password), "timestamp": now_iso(), "active": True})


def create_token(user: dict[str, Any]) -> tuple[str, int]:
    s = get_settings()
    expires = s.jwt_expire_minutes * 60
    payload = {"sub": user["username"], "role": user["role"], "exp": utcnow() + timedelta(seconds=expires)}
    return jwt.encode(payload, s.jwt_secret, algorithm=s.jwt_algorithm), expires


def authenticate(username: str, password: str) -> dict[str, Any] | None:
    user = get_repository().get("users", username)
    if not user or not user.get("active", True) or not verify_password(password, user.get("password_hash", "")):
        return None
    return user


def current_user(request: Request, creds: HTTPAuthorizationCredentials | None = Depends(bearer)) -> dict[str, Any]:
    s = get_settings()
    api_key = request.headers.get("x-api-key")
    if api_key and s.ingest_api_key and hmac.compare_digest(api_key, s.ingest_api_key):
        return COLLECTOR
    if not creds:
        if not s.auth_enabled:
            return ANONYMOUS
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated", {"WWW-Authenticate": "Bearer"})
    try:
        payload = jwt.decode(creds.credentials, s.jwt_secret, algorithms=[s.jwt_algorithm])
    except jwt.PyJWTError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, f"Invalid token: {exc}") from exc
    user = get_repository().get("users", payload.get("sub", ""))
    if not user or not user.get("active", True):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "User not found or disabled")
    return user


def require(permission: str):
    def dep(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
        if not has_permission(user, permission):
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"Role '{user.get('role')}' lacks '{permission}'")
        return user

    return dep


def audit(user: dict[str, Any] | None, action: str, resource: str, details: dict[str, Any] | None = None) -> None:
    """Append-only evidence access / change trail stored in MongoDB."""
    actor = user or ANONYMOUS
    try:
        get_repository().index("audit", {
            "id": new_id("audit"), "timestamp": now_iso(), "actor": actor["username"], "role": actor.get("role"),
            "action": action, "resource": resource, "details": details or {},
        })
    except Exception:  # auditing must never break the request
        pass
