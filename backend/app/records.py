"""
Saved reports: one record per date/shift (or date/crew), every save audited.

A page sends two things: an opaque `data` snapshot that re-renders the report
exactly as it was submitted, and an `entries` bundle of flat rows. The snapshot
is the record; the rows exist so the dashboards can ask real questions. Rows are
deleted and re-inserted on every save, so they can never drift from the
snapshot — history lives in report_revisions, never in the rows.
"""

from __future__ import annotations

import json
from datetime import date as Date
from datetime import datetime, time, timedelta, timezone
from typing import Any, Optional

from psycopg.types.json import Jsonb

from . import db
from .config import CREW_CODES, LATE_AFTER_HOURS, REPORT_KINDS, SHIFT_CODES

IST = timezone(timedelta(hours=5, minutes=30))

MAX_ROWS_PER_TABLE = 2000      # a shift cannot plausibly need more
MAX_CHANGES_LOGGED = 300       # a diff longer than this is summarised instead

# When each shift finishes, for deciding whether a record was entered late.
SHIFT_ENDS = {"A": (14, 0), "B": (22, 0), "C": (6, 0), "G.S": (17, 0)}
SHIFT_ENDS_NEXT_DAY = {"C"}


class RecordError(Exception):
    """Bad input from a client; the router turns this into a 400."""


class Conflict(Exception):
    """Someone else saved this record first."""

    def __init__(self, current: dict):
        super().__init__("This record was changed by someone else.")
        self.current = current


# ─────────────────────────── keys and validation ─────────────────────────────

def kind_or_error(kind: str):
    spec = REPORT_KINDS.get(kind)
    if not spec:
        raise RecordError(f"Unknown report kind '{kind}'.")
    return spec


def normalise_key(kind: str, report_date: Any, shift: Optional[str],
                  crew: Optional[str]) -> tuple[Date, Optional[str], Optional[str]]:
    """Validate one record's identity and drop the parts the kind does not use."""
    spec = kind_or_error(kind)

    if isinstance(report_date, Date):
        day = report_date
    else:
        try:
            day = Date.fromisoformat(str(report_date)[:10])
        except ValueError:
            raise RecordError("report_date must be a date like 2026-11-28.")

    if spec.uses_shift:
        shift = (shift or "").strip()
        if shift not in SHIFT_CODES:
            raise RecordError(f"shift must be one of {', '.join(SHIFT_CODES)}.")
        if kind != "attendance" and shift == "G.S":
            raise RecordError("The shift reports cover shifts A, B and C.")
    else:
        shift = None

    if spec.uses_crew:
        crew = (crew or "").strip().lower()
        if crew not in CREW_CODES:
            raise RecordError(f"crew must be one of {', '.join(CREW_CODES)}.")
    else:
        crew = None

    return day, shift, crew


def entered_late(day: Date, shift: Optional[str], now: Optional[datetime] = None) -> bool:
    """True when the record arrives more than LATE_AFTER_HOURS after its shift."""
    now = now or datetime.now(IST)
    hour, minute = SHIFT_ENDS.get(shift or "", (23, 59))
    ends = datetime.combine(day, time(hour, minute), tzinfo=IST)
    if shift in SHIFT_ENDS_NEXT_DAY:
        ends += timedelta(days=1)
    return now > ends + timedelta(hours=LATE_AFTER_HOURS)


# ─────────────────────────── the diff for the audit trail ────────────────────

def _flatten(value: Any, prefix: str = "", out: Optional[dict] = None) -> dict:
    """Flatten a snapshot to {"rows[2].status": "Absent"} so two can be compared."""
    if out is None:
        out = {}
    if isinstance(value, dict):
        for key, item in value.items():
            _flatten(item, f"{prefix}.{key}" if prefix else str(key), out)
    elif isinstance(value, list):
        for i, item in enumerate(value):
            _flatten(item, f"{prefix}[{i}]", out)
    else:
        out[prefix] = value
    return out


def diff(old: Any, new: Any) -> list[dict]:
    """Field-level changes between two snapshots, newest value last."""
    a, b = _flatten(old or {}), _flatten(new or {})
    changes = []
    for field in sorted(set(a) | set(b)):
        before, after = a.get(field), b.get(field)
        if before != after:
            changes.append({"field": field, "from": before, "to": after})
            if len(changes) > MAX_CHANGES_LOGGED:
                return changes[:MAX_CHANGES_LOGGED] + [
                    {"field": "…", "from": None,
                     "to": f"and more — {len(set(a) | set(b))} fields compared"}]
    return changes


# ─────────────────────────── reading ────────────────────────────────────────

def public_report(row: dict, with_data: bool = False) -> dict:
    out = {
        "id": str(row["id"]),
        "kind": row["kind"],
        "label": REPORT_KINDS[row["kind"]].label if row["kind"] in REPORT_KINDS else row["kind"],
        "report_date": row["report_date"].isoformat(),
        "shift": row.get("shift"),
        "crew": row.get("crew"),
        "summary": row.get("summary") or {},
        "is_late": row.get("is_late", False),
        "version": row.get("version", 1),
        "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
        "updated_at": row["updated_at"].isoformat() if row.get("updated_at") else None,
        "saved_by": row.get("saved_by") or "",
        "saved_by_name": row.get("saved_by_name") or "",
        "created_by_username": row.get("created_by_username") or "",
    }
    if with_data:
        out["data"] = row.get("data") or {}
    return out


_SELECT = """
    SELECT r.*,
           u.username  AS saved_by,
           u.full_name AS saved_by_name,
           c.username  AS created_by_username
      FROM reports r
      LEFT JOIN users u ON u.id = r.updated_by
      LEFT JOIN users c ON c.id = r.created_by
"""


def find(org_id: str, kind: str, day: Date, shift: Optional[str],
         crew: Optional[str]) -> Optional[dict]:
    return db.one(
        _SELECT + """
        WHERE r.org_id = %s AND r.kind = %s AND r.report_date = %s
          AND COALESCE(r.shift, '') = COALESCE(%s, '')
          AND COALESCE(r.crew, '')  = COALESCE(%s, '')
        """,
        (org_id, kind, day, shift, crew),
    )


def get(org_id: str, report_id: str) -> Optional[dict]:
    return db.one(_SELECT + " WHERE r.org_id = %s AND r.id = %s", (org_id, report_id))


def listing(org_id: str, kinds: Optional[list[str]] = None,
            date_from: Optional[str] = None, date_to: Optional[str] = None,
            shift: Optional[str] = None, crew: Optional[str] = None,
            limit: int = 50, offset: int = 0) -> list[dict]:
    where = ["r.org_id = %s"]
    params: list[Any] = [org_id]
    if kinds:
        where.append("r.kind = ANY(%s)")
        params.append(kinds)
    if date_from:
        where.append("r.report_date >= %s")
        params.append(date_from)
    if date_to:
        where.append("r.report_date <= %s")
        params.append(date_to)
    if shift:
        where.append("r.shift = %s")
        params.append(shift)
    if crew:
        where.append("r.crew = %s")
        params.append(crew)
    params.extend([min(max(limit, 1), 200), max(offset, 0)])
    rows = db.query(
        _SELECT + " WHERE " + " AND ".join(where) +
        " ORDER BY r.report_date DESC, r.kind, r.shift NULLS LAST LIMIT %s OFFSET %s",
        tuple(params),
    )
    return [public_report(r) for r in rows]


def history(org_id: str, report_id: str, limit: int = 50) -> list[dict]:
    rows = db.query(
        """SELECT id, version, action, username, full_name, changes, created_at
             FROM report_revisions
            WHERE org_id = %s AND report_id = %s
            ORDER BY version DESC
            LIMIT %s""",
        (org_id, report_id, min(max(limit, 1), 200)),
    )
    return [{
        "version": r["version"],
        "action": r["action"],
        "username": r["username"],
        "full_name": r["full_name"],
        "at": r["created_at"].isoformat(),
        "changes": r["changes"] or [],
    } for r in rows]


# ─────────────────────────── writing ────────────────────────────────────────

def _rows(entries: Any, key: str) -> list[dict]:
    rows = (entries or {}).get(key) or []
    if not isinstance(rows, list):
        raise RecordError(f"entries.{key} must be a list.")
    if len(rows) > MAX_ROWS_PER_TABLE:
        raise RecordError(f"entries.{key} has too many rows (limit {MAX_ROWS_PER_TABLE}).")
    return [r for r in rows if isinstance(r, dict)]


def _text(row: dict, *names: str, default: str = "") -> str:
    for name in names:
        if row.get(name) not in (None, ""):
            return str(row[name])[:300]
    return default


def _int(row: dict, *names: str) -> int:
    for name in names:
        value = row.get(name)
        if value in (None, ""):
            continue
        try:
            return int(float(str(value).strip()))
        except (TypeError, ValueError):
            return 0
    return 0


def _person_map(org_id: str) -> dict:
    return {r["emp_code"]: r["id"]
            for r in db.query("SELECT id, emp_code FROM persons WHERE org_id = %s", (org_id,))}


def _write_children(cur, report_id: str, org_id: str, kind: str, day: Date,
                    shift: Optional[str], crew: Optional[str], entries: Any) -> dict:
    """Replace the normalized rows for this record. Returns what was written."""
    counts = {}
    people = _person_map(org_id) if kind in ("attendance", "manpower") else {}

    if kind == "attendance":
        cur.execute("DELETE FROM attendance_entries WHERE report_id = %s", (report_id,))
        rows = _rows(entries, "attendance")
        payload = [(
            report_id, org_id, day, shift or "",
            people.get(_text(r, "emp_code", "id")),
            _text(r, "emp_code", "id"),
            _text(r, "name", "person_name"),
            _text(r, "designation", "desig"),
            _text(r, "section"),
            _text(r, "status"),
            _text(r, "reason"),
            i,
        ) for i, r in enumerate(rows)]
        if payload:
            cur.executemany(
                """INSERT INTO attendance_entries
                   (report_id, org_id, report_date, shift, person_id, emp_code,
                    person_name, designation, section, status, reason, sort_order)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""", payload)
        counts["attendance"] = len(payload)

    if kind in ("shift_production", "shift_operations"):
        cur.execute("DELETE FROM production_entries WHERE report_id = %s", (report_id,))
        default_origin = "production_sheet" if kind == "shift_production" else "ops_sm"
        rows = _rows(entries, "production")
        payload = [(
            report_id, org_id, day, shift or "",
            _text(r, "origin", default=default_origin),
            _text(r, "kind", "type"),
            _text(r, "seam"),
            _text(r, "sector"),
            _int(r, "trips"),
            _text(r, "remarks"),
            i,
        ) for i, r in enumerate(rows)]
        if payload:
            cur.executemany(
                """INSERT INTO production_entries
                   (report_id, org_id, report_date, shift, origin, kind, seam,
                    sector, trips, remarks, sort_order)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""", payload)
        counts["production"] = len(payload)

    if kind == "shift_operations":
        cur.execute("DELETE FROM ops_rows WHERE report_id = %s", (report_id,))
        rows = _rows(entries, "ops")
        payload = [(
            report_id, org_id, day, shift or "",
            _int(r, "section_no"),
            _text(r, "section_name"),
            _text(r, "line_no", "line"),
            _text(r, "parameter"),
            _text(r, "status"),
            _text(r, "metrics"),
            _text(r, "remarks"),
            i,
        ) for i, r in enumerate(rows)]
        if payload:
            cur.executemany(
                """INSERT INTO ops_rows
                   (report_id, org_id, report_date, shift, section_no, section_name,
                    line_no, parameter, status, metrics, remarks, sort_order)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""", payload)
        counts["ops"] = len(payload)

    if kind == "manpower":
        cur.execute("DELETE FROM manpower_entries WHERE report_id = %s", (report_id,))
        rows = _rows(entries, "manpower")
        payload = [(
            report_id, org_id, day, crew or "",
            _text(r, "location"),
            _text(r, "shift"),
            people.get(_text(r, "emp_code", "id")),
            _text(r, "emp_code", "id"),
            _text(r, "name", "person_name"),
            i,
        ) for i, r in enumerate(rows)]
        if payload:
            cur.executemany(
                """INSERT INTO manpower_entries
                   (report_id, org_id, report_date, crew, location, shift,
                    person_id, emp_code, person_name, sort_order)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""", payload)
        counts["manpower"] = len(payload)

    return counts


def save(*, org_id: str, user: dict, kind: str, report_date: Any,
         shift: Optional[str] = None, crew: Optional[str] = None,
         data: Any = None, summary: Any = None, entries: Any = None,
         expect_version: Optional[int] = None) -> dict:
    """Create or update one record, writing its revision and rows in one go."""
    day, shift, crew = normalise_key(kind, report_date, shift, crew)
    data = data if isinstance(data, dict) else {}
    summary = summary if isinstance(summary, dict) else {}

    existing = find(org_id, kind, day, shift, crew)
    if existing and expect_version is not None and int(expect_version) != existing["version"]:
        raise Conflict(public_report(existing))

    changes = diff(existing["data"] if existing else {}, data)
    action = "updated" if existing else "created"
    version = (existing["version"] + 1) if existing else 1
    late = entered_late(day, shift)
    user_id = str(user["id"])

    with db.transaction() as cur:
        if existing:
            cur.execute(
                """UPDATE reports
                      SET data = %s, summary = %s, is_late = %s, version = %s,
                          updated_by = %s, updated_at = NOW()
                    WHERE id = %s
                RETURNING id""",
                (Jsonb(data), Jsonb(summary), late, version, user_id, existing["id"]))
            report_id = cur.fetchone()["id"]
        else:
            cur.execute(
                """INSERT INTO reports
                   (org_id, kind, report_date, shift, crew, data, summary,
                    is_late, version, created_by, updated_by)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                RETURNING id""",
                (org_id, kind, day, shift, crew, Jsonb(data), Jsonb(summary),
                 late, version, user_id, user_id))
            report_id = cur.fetchone()["id"]

        counts = _write_children(cur, report_id, org_id, kind, day, shift, crew, entries)

        cur.execute(
            """INSERT INTO report_revisions
               (report_id, org_id, user_id, username, full_name, action, version,
                changes, data)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (report_id, org_id, user_id, user.get("username", ""),
             user.get("full_name", "") or "", action, version,
             Jsonb(changes), Jsonb(data)))

    saved = get(org_id, str(report_id))
    out = public_report(saved, with_data=False)
    out["action"] = action
    out["changed_fields"] = len(changes)
    out["rows_written"] = counts
    return out


# ─────────────────────────── persons ────────────────────────────────────────

def list_persons(org_id: str) -> list[dict]:
    rows = db.query(
        """SELECT emp_code, name, designation, section, crew, is_active
             FROM persons WHERE org_id = %s
            ORDER BY crew, section, name""", (org_id,))
    return [dict(r) for r in rows]


def sync_persons(org_id: str, people: list[dict]) -> dict:
    """Upsert the roster into persons, keyed on emp_code.

    roster-config.js stays the source of truth for the forms; this table is what
    lets attendance and manpower rows point at a person.
    """
    if not isinstance(people, list) or not people:
        raise RecordError("Send a list of people from roster-config.js.")
    if len(people) > 5000:
        raise RecordError("That is more people than an organisation can hold.")

    payload = []
    for p in people:
        if not isinstance(p, dict):
            continue
        code = _text(p, "emp_code", "id")
        name = _text(p, "name")
        if not code or not name:
            continue
        payload.append((org_id, code, name, _text(p, "designation", "desig"),
                        _text(p, "section"), _text(p, "crew", default="dvc").lower()))
    if not payload:
        raise RecordError("None of those entries had both an id and a name.")

    before = db.one("SELECT COUNT(*) AS n FROM persons WHERE org_id = %s", (org_id,))
    with db.transaction() as cur:
        cur.executemany(
            """INSERT INTO persons (org_id, emp_code, name, designation, section, crew)
               VALUES (%s,%s,%s,%s,%s,%s)
               ON CONFLICT (org_id, emp_code) DO UPDATE
                   SET name = EXCLUDED.name,
                       designation = EXCLUDED.designation,
                       section = EXCLUDED.section,
                       crew = EXCLUDED.crew,
                       is_active = TRUE,
                       updated_at = NOW()""", payload)
    after = db.one("SELECT COUNT(*) AS n FROM persons WHERE org_id = %s", (org_id,))
    return {
        "received": len(payload),
        "added": (after["n"] if after else 0) - (before["n"] if before else 0),
        "total": after["n"] if after else 0,
    }
