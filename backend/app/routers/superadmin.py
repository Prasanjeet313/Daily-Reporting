"""
Product owner console: see every organisation and set its trial / plan dates.

This sits above the per-organisation admin. An organisation's own admin can pay
for access; only the owner can grant it by hand, which is what you need when a
customer is being onboarded, a trial should run longer, or billing starts on an
agreed date.

Every change goes through service.set_access, so it is always recorded in
access_changes with who made it and why.
"""

from __future__ import annotations

import datetime as dt
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator

from .. import service
from ..deps import require_superadmin

router = APIRouter(prefix="/api/super", tags=["superadmin"])


def org_uuid(org_id: str) -> str:
    """Reject a malformed id here; Postgres would otherwise raise and 500."""
    try:
        return str(uuid.UUID(org_id))
    except (ValueError, AttributeError, TypeError):
        raise HTTPException(404, "Organisation not found.")

# A sanity bound on hand-set dates: a typo of 20267 instead of 2026 should be
# refused rather than granting access for 18,000 years.
MAX_YEARS_AHEAD = 10


class SetAccess(BaseModel):
    """
    Any field left out is not touched. A field sent as null is cleared, which is
    how you end a trial or revoke granted access.
    """

    trial_ends_at: dt.datetime | None = None
    plan_ends_at: dt.datetime | None = None
    plan_code: str | None = Field(default=None, max_length=40)
    note: str = Field(default="", max_length=500)

    @field_validator("trial_ends_at", "plan_ends_at")
    @classmethod
    def _sane_date(cls, value: dt.datetime | None) -> dt.datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:                      # treat a bare datetime as UTC
            value = value.replace(tzinfo=dt.timezone.utc)
        limit = service.now() + dt.timedelta(days=365 * MAX_YEARS_AHEAD)
        if value > limit:
            raise ValueError(f"that date is more than {MAX_YEARS_AHEAD} years away")
        return value


@router.get("/organisations")
def organisations(owner: dict = Depends(require_superadmin)):
    """Every organisation, with access state, size and how recently it was used."""
    orgs = service.all_organisations()
    return {
        "organisations": orgs,
        "counts": {
            "total": len(orgs),
            "active": sum(1 for o in orgs if o["access"]["active"]),
            "on_trial": sum(1 for o in orgs if o["access"]["reason"] == "trial"),
            "paid": sum(1 for o in orgs if o["access"]["reason"] == "subscription"),
            "lapsed": sum(1 for o in orgs if not o["access"]["active"]),
        },
        "server_time": service.now().isoformat(),
    }


@router.patch("/organisations/{org_id}")
def set_access(org_id: str, body: SetAccess,
               owner: dict = Depends(require_superadmin)):
    """Set trial / plan dates by hand. Only the fields sent are changed."""
    sent = body.model_dump(exclude_unset=True)
    sent.pop("note", None)
    if not sent:
        raise HTTPException(400, "Nothing to change.")

    org = service.set_access(org_uuid(org_id), sent, actor=owner, note=body.note)
    return {
        "organisation": {
            "id": str(org["id"]),
            "name": org["name"],
            "slug": org["slug"],
            "trial_ends_at": org["trial_ends_at"].isoformat() if org["trial_ends_at"] else None,
            "plan_code": org["plan_code"],
            "plan_ends_at": org["plan_ends_at"].isoformat() if org["plan_ends_at"] else None,
        },
        "access": service.access_state(org),
    }


@router.get("/organisations/{org_id}/history")
def history(org_id: str, limit: int = 50,
            owner: dict = Depends(require_superadmin)):
    """Who changed this organisation's access, when, and why."""
    oid = org_uuid(org_id)
    if not service.get_org(oid):
        raise HTTPException(404, "Organisation not found.")
    return {"changes": service.access_history(oid, min(max(limit, 1), 200))}
