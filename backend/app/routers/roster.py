"""The duty roster: read it from a report page, upload it from the console."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from .. import roster
from ..deps import principal, require_active_subscription, require_admin

router = APIRouter(tags=["roster"])


class RegisterBody(BaseModel):
    # One entry per duty unit: a DVC employee, a home guard, or a vehicle with
    # the one or two drivers who man it. Sent by the console from
    # roster-config.js; see rosterUnits() in admin.html.
    units: list[dict] = Field(default_factory=list)


class SwapBody(BaseModel):
    a: str
    b: str
    date_from: str = ""
    date_to: str = ""


class UploadBody(BaseModel):
    # One entry per cell of the roster sheet. The browser parses the file and
    # sends this; see the uploader in admin.html for why the parsing is there.
    rows: list[dict] = Field(default_factory=list)
    mode: str = "merge"
    filename: str = ""
    note: str = ""
    source: str = "upload"


# ── reading: every report page asks for the range it is about to draw ────────

@router.get("/api/roster")
def read_roster(date_from: str = Query(alias="from"),
                date_to: str = Query(alias="to"),
                p: dict = Depends(principal),
                org: dict = Depends(require_active_subscription)):
    """The shifts for a date range, as { date: { unit_code: shift } }.

    Any signed-in employee may read this: it is the same roster already pinned
    on the notice board, and a page cannot draw the day without it.
    """
    try:
        return {
            "from": date_from,
            "to": date_to,
            "days": roster.days(str(org["id"]), date_from, date_to),
        }
    except roster.RosterError as exc:
        raise HTTPException(400, str(exc))


@router.get("/api/roster/people")
def read_people(crew: str = Query(default=""),
                p: dict = Depends(principal),
                org: dict = Depends(require_active_subscription)):
    """The manpower register: name, designation, employee id, phone."""
    return {"people": roster.people(str(org["id"]), crew)}


# ── the console ──────────────────────────────────────────────────────────────

@router.get("/api/admin/roster")
def roster_summary(admin: dict = Depends(require_admin),
                   org: dict = Depends(require_active_subscription)):
    return {
        "coverage": roster.coverage(str(org["id"])),
        "uploads": roster.uploads(str(org["id"])),
        "shifts": list(roster.SHIFTS),
        "registered": roster.registered(str(org["id"])),
    }


@router.get("/api/admin/roster/units")
def list_units(crew: str = Query(default=""),
               admin: dict = Depends(require_admin),
               org: dict = Depends(require_active_subscription)):
    return {"units": roster.units(str(org["id"]), crew)}


@router.post("/api/admin/roster/register")
def register_units(body: RegisterBody,
                   admin: dict = Depends(require_admin),
                   org: dict = Depends(require_active_subscription)):
    """Refresh the two registers — duty units and the people who man them."""
    try:
        return roster.sync_register(str(org["id"]), body.units)
    except roster.RosterError as exc:
        raise HTTPException(400, str(exc))


@router.post("/api/admin/roster/swap")
def swap_units(body: SwapBody,
               admin: dict = Depends(require_admin),
               org: dict = Depends(require_active_subscription)):
    """Hand two units' rosters to each other — the vehicle-swap amendment."""
    try:
        return roster.swap(str(org["id"]), body.a, body.b, admin,
                           date_from=body.date_from, date_to=body.date_to)
    except roster.RosterError as exc:
        raise HTTPException(400, str(exc))


@router.post("/api/admin/roster/upload")
def upload_roster(body: UploadBody,
                  admin: dict = Depends(require_admin),
                  org: dict = Depends(require_active_subscription)):
    try:
        return roster.upload(str(org["id"]), admin, body.rows, mode=body.mode,
                             filename=body.filename, note=body.note,
                             source=body.source or "upload")
    except roster.RosterError as exc:
        raise HTTPException(400, str(exc))


@router.delete("/api/admin/roster")
def clear_roster(date_from: str = Query(alias="from"),
                 date_to: str = Query(alias="to"),
                 admin: dict = Depends(require_admin),
                 org: dict = Depends(require_active_subscription)):
    try:
        return roster.clear(str(org["id"]), date_from, date_to)
    except roster.RosterError as exc:
        raise HTTPException(400, str(exc))
