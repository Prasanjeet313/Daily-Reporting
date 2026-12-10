"""Admin console: manage employee accounts and see the subscription."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import db, service
from ..config import FEATURE_LABELS, MAX_USERS_PER_ORG, USER_FEATURES
from ..deps import current_org, require_admin
from ..security import hash_password, password_problem

router = APIRouter(prefix="/api/admin", tags=["admin"])


class NewEmployee(BaseModel):
    username: str = Field(min_length=3, max_length=40)
    password: str = Field(min_length=8, max_length=72)
    full_name: str = ""
    email: str | None = None
    features: list[str] | None = None


class UpdateEmployee(BaseModel):
    full_name: str | None = None
    email: str | None = None
    features: list[str] | None = None
    is_active: bool | None = None


class ResetPassword(BaseModel):
    password: str = Field(min_length=8, max_length=72)


@router.get("/overview")
def overview(admin: dict = Depends(require_admin), org: dict = Depends(current_org)):
    users = service.list_users(str(org["id"]))
    return {
        "organisation": {
            "id": str(org["id"]),
            "name": org["name"],
            "code": org["slug"],
            "created_at": org["created_at"].isoformat() if org.get("created_at") else None,
        },
        "access": service.access_state(org),
        "employee_limit": MAX_USERS_PER_ORG or None,
        "counts": {
            "employees": sum(1 for u in users if u["role"] == "user"),
            "admins": sum(1 for u in users if u["role"] == "admin"),
            "active": sum(1 for u in users if u["is_active"]),
        },
        "available_features": [
            {"key": k, "label": FEATURE_LABELS.get(k, k)} for k in USER_FEATURES
        ],
        "employees": [service.public_user(u) for u in users],
        "subscriptions": service.subscription_history(str(org["id"])),
    }


@router.get("/employees")
def list_employees(admin: dict = Depends(require_admin), org: dict = Depends(current_org)):
    return {"employees": [service.public_user(u) for u in service.list_users(str(org["id"]))]}


@router.post("/employees", status_code=201)
def add_employee(body: NewEmployee,
                 admin: dict = Depends(require_admin),
                 org: dict = Depends(current_org)):
    user = service.create_user(
        org_id=str(org["id"]),
        username=body.username,
        password=body.password,
        role="user",
        full_name=body.full_name,
        email=body.email,
        features=body.features,
    )
    return service.public_user(user)


def _employee_or_404(org_id: str, user_id: str) -> dict:
    row = db.one("SELECT * FROM users WHERE id = %s AND org_id = %s", (user_id, org_id))
    if not row:
        raise HTTPException(404, "Employee not found.")
    return dict(row)


@router.patch("/employees/{user_id}")
def update_employee(user_id: str, body: UpdateEmployee,
                    admin: dict = Depends(require_admin),
                    org: dict = Depends(current_org)):
    target = _employee_or_404(str(org["id"]), user_id)
    if target["role"] == "admin" and body.is_active is False and str(target["id"]) == str(admin["id"]):
        raise HTTPException(400, "You cannot disable your own administrator account.")

    sets, params = [], []
    if body.full_name is not None:
        sets.append("full_name = %s"); params.append(body.full_name.strip()[:120])
    if body.email is not None:
        sets.append("email = %s"); params.append(body.email or None)
    if body.features is not None:
        allowed = [f for f in body.features if f in USER_FEATURES]
        sets.append("features = %s"); params.append(allowed)
    if body.is_active is not None:
        sets.append("is_active = %s"); params.append(body.is_active)
    if not sets:
        return service.public_user(target)

    params.extend([user_id, str(org["id"])])
    row = db.one(
        f"UPDATE users SET {', '.join(sets)} WHERE id = %s AND org_id = %s RETURNING *",
        tuple(params),
    )
    return service.public_user(dict(row))


@router.post("/employees/{user_id}/password")
def reset_password(user_id: str, body: ResetPassword,
                   admin: dict = Depends(require_admin),
                   org: dict = Depends(current_org)):
    problem = password_problem(body.password)
    if problem:
        raise HTTPException(400, problem)
    _employee_or_404(str(org["id"]), user_id)
    db.execute("UPDATE users SET password_hash = %s WHERE id = %s AND org_id = %s",
               (hash_password(body.password), user_id, str(org["id"])))
    return {"ok": True}


@router.delete("/employees/{user_id}")
def delete_employee(user_id: str,
                    admin: dict = Depends(require_admin),
                    org: dict = Depends(current_org)):
    target = _employee_or_404(str(org["id"]), user_id)
    if str(target["id"]) == str(admin["id"]):
        raise HTTPException(400, "You cannot delete your own account.")
    if target["role"] == "admin":
        remaining = db.one(
            "SELECT COUNT(*) AS n FROM users WHERE org_id = %s AND role = 'admin' AND is_active",
            (str(org["id"]),))
        if remaining and remaining["n"] <= 1:
            raise HTTPException(400, "An organisation must keep at least one administrator.")
    db.execute("DELETE FROM users WHERE id = %s AND org_id = %s", (user_id, str(org["id"])))
    return {"ok": True}
