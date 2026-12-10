"""Saved reports: list, open, save, and the change history."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from .. import records
from ..config import REPORT_KINDS
from ..deps import principal, require_active_subscription, require_admin

router = APIRouter(prefix="/api", tags=["records"])


class SaveBody(BaseModel):
    kind: str
    report_date: str
    shift: Optional[str] = None
    crew: Optional[str] = None
    data: dict = Field(default_factory=dict)
    summary: dict = Field(default_factory=dict)
    entries: dict = Field(default_factory=dict)
    # The version the page loaded. Sent back so a second person's edit is not
    # silently overwritten; `force` says "yes, overwrite it anyway".
    version: Optional[int] = None
    force: bool = False


class SyncBody(BaseModel):
    people: list[dict]


def _may(p: dict, kind: str) -> None:
    try:
        spec = records.kind_or_error(kind)
    except records.RecordError as exc:
        raise HTTPException(400, str(exc))
    user = p["user"]
    if user.get("role") == "admin":
        return
    if spec.feature not in (user.get("features") or []):
        raise HTTPException(403, f"Your account does not have access to {spec.label}.")


def _readable_kinds(p: dict) -> list[str]:
    user = p["user"]
    if user.get("role") == "admin":
        return list(REPORT_KINDS)
    features = user.get("features") or []
    return [k for k, spec in REPORT_KINDS.items() if spec.feature in features]


@router.get("/reports")
def list_reports(kind: Optional[str] = Query(default=None,
                                             description="one kind, or several comma separated"),
                 date_from: Optional[str] = Query(default=None, alias="from"),
                 date_to: Optional[str] = Query(default=None, alias="to"),
                 shift: Optional[str] = None,
                 crew: Optional[str] = None,
                 limit: int = 50,
                 offset: int = 0,
                 p: dict = Depends(principal),
                 org: dict = Depends(require_active_subscription)):
    allowed = _readable_kinds(p)
    if kind:
        asked = [k.strip() for k in kind.split(",") if k.strip()]
        for k in asked:
            _may(p, k)
        kinds = asked
    else:
        kinds = allowed
    if not kinds:
        return {"reports": [], "kinds": []}
    return {
        "reports": records.listing(str(org["id"]), kinds=kinds, date_from=date_from,
                                   date_to=date_to, shift=shift, crew=crew,
                                   limit=limit, offset=offset),
        "kinds": [{"key": k, "label": REPORT_KINDS[k].label} for k in allowed],
    }


@router.get("/reports/current")
def current_report(kind: str, date: str, shift: Optional[str] = None,
                   crew: Optional[str] = None,
                   p: dict = Depends(principal),
                   org: dict = Depends(require_active_subscription)):
    """What the report page asks for when its date / shift / crew changes."""
    _may(p, kind)
    try:
        day, shift, crew = records.normalise_key(kind, date, shift, crew)
    except records.RecordError as exc:
        raise HTTPException(400, str(exc))

    row = records.find(str(org["id"]), kind, day, shift, crew)
    if not row:
        return {"found": False}
    return {"found": True, "report": records.public_report(row, with_data=True)}


@router.get("/reports/{report_id}")
def read_report(report_id: str,
                p: dict = Depends(principal),
                org: dict = Depends(require_active_subscription)):
    row = records.get(str(org["id"]), report_id)
    if not row:
        raise HTTPException(404, "That record does not exist.")
    _may(p, row["kind"])
    return {"report": records.public_report(row, with_data=True)}


@router.get("/reports/{report_id}/history")
def read_history(report_id: str, limit: int = 50,
                 p: dict = Depends(principal),
                 org: dict = Depends(require_active_subscription)):
    row = records.get(str(org["id"]), report_id)
    if not row:
        raise HTTPException(404, "That record does not exist.")
    _may(p, row["kind"])
    return {
        "report": records.public_report(row),
        "history": records.history(str(org["id"]), report_id, limit),
    }


@router.put("/reports")
def save_report(body: SaveBody,
                p: dict = Depends(principal),
                org: dict = Depends(require_active_subscription)):
    _may(p, body.kind)
    try:
        return records.save(
            org_id=str(org["id"]),
            user=p["user"],
            kind=body.kind,
            report_date=body.report_date,
            shift=body.shift,
            crew=body.crew,
            data=body.data,
            summary=body.summary,
            entries=body.entries,
            expect_version=None if body.force else body.version,
        )
    except records.RecordError as exc:
        raise HTTPException(400, str(exc))
    except records.Conflict as exc:
        raise HTTPException(409, {
            "message": (f"{exc.current.get('saved_by') or 'Someone else'} saved this record "
                        f"first. Reload it before saving, or save again to overwrite."),
            "current": exc.current,
        })


@router.get("/persons")
def list_persons(p: dict = Depends(principal),
                 org: dict = Depends(require_active_subscription)):
    return {"persons": records.list_persons(str(org["id"]))}


@router.post("/persons/sync")
def sync_persons(body: SyncBody,
                 admin: dict = Depends(require_admin),
                 org: dict = Depends(require_active_subscription)):
    """Seed / refresh persons from roster-config.js (sent by the browser)."""
    try:
        return records.sync_persons(str(org["id"]), body.people)
    except records.RecordError as exc:
        raise HTTPException(400, str(exc))
