"""Sign-up for an organisation (admin) and sign-in for everyone."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import service
from ..config import ADMIN_FEATURES, USER_FEATURES
from ..deps import current_org, current_user
from ..security import create_token, verify_password

router = APIRouter(prefix="/api/auth", tags=["auth"])


class RegisterBody(BaseModel):
    organisation: str = Field(min_length=2, max_length=120)
    org_code: str = Field(min_length=2, max_length=40)
    username: str = Field(min_length=3, max_length=40)
    password: str = Field(min_length=8, max_length=72)
    full_name: str = ""
    email: str | None = None


class LoginBody(BaseModel):
    org_code: str
    username: str
    password: str


def _session(user: dict, org: dict) -> dict:
    token, ttl = create_token(
        user_id=str(user["id"]),
        org_id=str(user["org_id"]),
        role=user["role"],
        username=user["username"],
        features=list(user.get("features") or []),
    )
    return {
        "token": token,
        "expires_in": ttl,
        "user": service.public_user(user),
        "organisation": {
            "id": str(org["id"]),
            "name": org["name"],
            "code": org["slug"],
        },
        "access": service.access_state(org),
    }


@router.post("/register")
def register_organisation(body: RegisterBody):
    """Creates the organisation and its first administrator."""
    org = service.create_organisation(body.organisation, body.org_code.lower().strip())
    admin = service.create_user(
        org_id=str(org["id"]),
        username=body.username,
        password=body.password,
        role="admin",
        full_name=body.full_name,
        email=body.email,
        features=ADMIN_FEATURES + USER_FEATURES,
    )
    return _session(admin, org)


@router.post("/login")
def login(body: LoginBody):
    org = service.get_org_by_slug(body.org_code.strip())
    user = service.find_user(str(org["id"]), body.username.strip()) if org else None
    # same message either way: do not reveal which half was wrong
    if not org or not user or not verify_password(body.password, user["password_hash"]):
        raise HTTPException(401, "Incorrect organisation code, username or password.")
    if not user.get("is_active", True):
        raise HTTPException(403, "This account has been disabled by your administrator.")

    service.touch_login(str(user["id"]))
    return _session(user, org)


@router.get("/me")
def me(user: dict = Depends(current_user), org: dict = Depends(current_org)):
    return {
        "user": service.public_user(user),
        "organisation": {"id": str(org["id"]), "name": org["name"], "code": org["slug"]},
        "access": service.access_state(org),
    }
