"""
The duty roster: who works which shift on which date — and who they are.

Two registers and one grid
--------------------------
`duty_units`  the things a shift can be given to. Not the same as people:
              DVC staff are rostered by Employee ID, home guards by the guard,
              and the drivers' sheet is a *vehicle* roster — vehicle 3111 works
              B shift whichever of its two drivers turns up for it.

`persons`     the humans: name, designation, employee id, phone. A vehicle has
              two of them (seat 1 and seat 2), everyone else one.

`roster_days` one cell of the signed roster sheet: a unit, a date, a shift.

Keeping those apart is what makes the awkward jobs one-liners. A relief driver
replacing a regular hand is an UPDATE on `persons` and the roster is untouched.
Two vehicles that have swapped their rosters is an UPDATE on `roster_days` and
nobody's phone number moves.

Why cells and not blocks: a roster is amended constantly — one person swaps a
night, another is posted to general shift for a fortnight. A cell can be
corrected on its own. A block cannot, without re-uploading the whole sheet.

Parsing an uploaded sheet lives in the browser (see admin.html), not here, so
the administrator can see a preview and fix a wrong column before anything is
committed. What arrives here is already normalised, and is re-checked anyway.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from typing import Iterable, Optional

from . import db

# A | B | C are the working shifts, G.S the general shift, OFF the weekly rest.
# G.S+C is the double: general shift and then the night behind it, which the
# vehicle roster really does hand out.
SHIFTS = ("A", "B", "C", "G.S", "G.S+C", "OFF")

# Spellings seen on real roster sheets. The key is what the cell says once it
# has been stripped, squeezed and upper-cased; the value is what gets stored.
SHIFT_ALIASES = {
    "A": "A", "SHIFT A": "A", "1": "A", "I": "A",
    "B": "B", "SHIFT B": "B", "2": "B", "II": "B",
    "C": "C", "SHIFT C": "C", "3": "C", "III": "C",
    "G.S": "G.S", "GS": "G.S", "G S": "G.S", "G-S": "G.S", "G": "G.S",
    "GEN": "G.S", "GENERAL": "G.S", "GENERAL SHIFT": "G.S", "GS.": "G.S",
    "G.S+C": "G.S+C", "GS+C": "G.S+C", "G+C": "G.S+C",
    "C+G.S": "G.S+C", "C+GS": "G.S+C", "G.S&C": "G.S+C",
    "OFF": "OFF", "O": "OFF", "REST": "OFF", "WO": "OFF", "W/O": "OFF",
    "WEEKLY OFF": "OFF", "OF": "OFF", "LEAVE": "OFF", "CL": "OFF",
}

BLANKISH = {"-", "--", "–", "—", "N/A", "NA", "NIL", "."}

CREW_KINDS = {"drivers": "vehicle", "home-guards": "guard", "homeguards": "guard"}

# An upload covering 200 people for a year is 73,000 cells. Beyond that the
# administrator has sent the wrong file.
MAX_CELLS = 120_000
MAX_RANGE_DAYS = 400
MAX_UNITS = 5_000


class RosterError(Exception):
    """Something about the upload is wrong and the administrator must see it."""


# ── small parsers ────────────────────────────────────────────────────────────

def squeeze(value) -> str:
    """Upper-cased, single-spaced: the form aliases are stored and looked up in."""
    return re.sub(r"\s+", " ", str(value or "").strip()).upper()


def normalise_shift(value) -> Optional[str]:
    """A cell's text to a stored shift code, or None if the cell means nothing.

    An empty cell and a dash both mean "no duty listed for this person today",
    which is not the same as OFF — OFF is a rostered rest day. Neither is
    stored, so the page falls back for that cell.
    """
    text = squeeze(value)
    if not text or text in BLANKISH:
        return None
    hit = SHIFT_ALIASES.get(text)
    if hit:
        return hit
    # "G.S + C" and "G.S+C" are the same cell written by two different clerks
    return SHIFT_ALIASES.get(text.replace(" ", ""))


def normalise_date(value) -> Optional[str]:
    """Anything date-shaped to YYYY-MM-DD, or None."""
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        return value.date().isoformat()
    if isinstance(value, dt.date):
        return value.isoformat()
    text = str(value).strip()
    if not text:
        return None
    try:
        return dt.date.fromisoformat(text[:10]).isoformat()
    except ValueError:
        return None


def _day(text: str, label: str) -> dt.date:
    iso = normalise_date(text)
    if not iso:
        raise RosterError(f"{label} must be a date like 2026-12-11.")
    return dt.date.fromisoformat(iso)


# ── the registers ────────────────────────────────────────────────────────────

def _alias_rows(unit_code: str, crew: str, kind: str, label: str,
                vehicle_no: str, people: list[dict]) -> list[str]:
    """Every spelling of a unit that an uploaded sheet might use.

    The user's own words for what identifies a row: "employee ids or unique
    (vehicle no, or in case of home guard name itself)". All three, then.
    """
    out = [squeeze(unit_code)]
    if vehicle_no:
        out += [squeeze(vehicle_no),
                "VEHICLE " + squeeze(vehicle_no),
                "VEHICLE NO. " + squeeze(vehicle_no),
                "VEHICLE NO " + squeeze(vehicle_no)]
    if kind != "vehicle":
        # a guard or a staff member is identified by their own name
        if label:
            out.append(squeeze(label))
        for p in people:
            if p.get("name"):
                out.append(squeeze(p["name"]))
    return [a for a in dict.fromkeys(out) if a]


def _split_people(unit: dict, unit_code: str, crew: str, kind: str) -> list[dict]:
    """The humans on one unit.

    The roster file writes a shared vehicle as one cell — "Aslam Ansari / Marup"
    with two phone numbers. On the sheet that is one row; in a register of people
    it is two men, each with their own number, and only one of them is driving
    today. Split on the slash and pair with the phones in order.
    """
    names = unit.get("names")
    if not isinstance(names, list) or not names:
        label = str(unit.get("label") or unit.get("name") or "")
        # only a shared vehicle holds two names in one cell; a person's own name
        # is left alone, slash and all
        names = re.split(r"\s*/\s*", label) if kind == "vehicle" else [label]
    names = [n for n in (str(x).strip() for x in names) if n]
    if not names:
        return []

    phones = unit.get("phones")
    if not isinstance(phones, list):
        # home guards carry a single "phone"; the vehicles carry a list
        phones = [phones or unit.get("phone")]
    # a leading space crept into one phone number in the roster file
    phones = [re.sub(r"[^0-9+]", "", str(p)) for p in phones]
    phones = [p for p in phones if p]

    out = []
    for i, name in enumerate(names):
        given = unit.get("emp_codes")
        emp = str(given[i]).strip() if isinstance(given, list) and len(given) > i else ""
        if not emp:
            # A DVC man and a home guard ARE the unit, so they keep its code. A
            # vehicle is not a person: its drivers are numbered off it, seat by
            # seat, until somebody knows their staff ids.
            emp = f"{unit_code}-{i + 1}" if kind == "vehicle" else unit_code
        person = {
            "emp_code": emp,
            "name": name,
            "designation": str(unit.get("designation") or "").strip(),
            "section": str(unit.get("section") or "").strip(),
            "crew": crew,
            "unit_code": unit_code,
            "seat": i + 1,
            "phone": phones[i] if i < len(phones) else "",
            # one man with two numbers keeps both
            "phone_alt": phones[1] if len(names) == 1 and len(phones) > 1 else "",
            "sort_order": int(unit.get("sort_order") or 0),
        }
        out.append(person)
    return out


def sync_register(org_id: str, units: list[dict]) -> dict:
    """Replace the two registers from the roster file, in one transaction.

    Everything not in the payload is marked inactive rather than deleted — a
    roster cell, an attendance row or a saved report may still point at it.
    """
    if not isinstance(units, list) or not units:
        raise RosterError("Send the crews from roster-config.js.")
    if len(units) > MAX_UNITS:
        raise RosterError("That is more units than an organisation can hold.")

    unit_rows: list[tuple] = []
    person_rows: list[tuple] = []
    aliases: dict[str, str] = {}
    ambiguous: set[str] = set()
    seen_person: set[str] = set()

    for i, unit in enumerate(units):
        if not isinstance(unit, dict):
            continue
        code = squeeze(unit.get("unit_code") or unit.get("emp_code") or unit.get("id"))
        if not code:
            continue
        crew = (str(unit.get("crew") or "dvc").strip().lower()) or "dvc"
        kind = CREW_KINDS.get(crew, "employee")
        label = str(unit.get("label") or unit.get("name") or "").strip()
        vehicle = str(unit.get("vehicle_no") or "").strip()
        if not vehicle and kind == "vehicle":
            # VH-3111 → 3111, and the designation says "Vehicle No. 3111" too
            m = re.search(r"(\d{3,})", code)
            vehicle = m.group(1) if m else ""
        shift_sections = unit.get("shift_sections")
        if not isinstance(shift_sections, dict):
            shift_sections = {}
        order = int(unit.get("sort_order") or (i + 1))

        unit_rows.append((org_id, code, crew, kind, label,
                          str(unit.get("designation") or "").strip(), vehicle,
                          str(unit.get("section") or "").strip(),
                          json.dumps(shift_sections), order))

        people = _split_people({**unit, "sort_order": order}, code, crew, kind)
        for p in people:
            if p["emp_code"] in seen_person:
                continue                       # a person belongs to one unit
            seen_person.add(p["emp_code"])
            person_rows.append((org_id, p["emp_code"], p["name"], p["designation"],
                                p["section"], p["crew"], p["unit_code"], p["seat"],
                                p["phone"], p["phone_alt"], p["sort_order"]))

        for alias in _alias_rows(code, crew, kind, label, vehicle, people):
            if alias in aliases and aliases[alias] != code:
                ambiguous.add(alias)           # two units answer to it: trust neither
            else:
                aliases[alias] = code

    for alias in ambiguous:
        aliases.pop(alias, None)
    for row in unit_rows:                      # a unit always answers to its own code
        aliases[row[1]] = row[1]

    if not unit_rows:
        raise RosterError("None of those entries had a code.")

    with db.transaction() as cur:
        cur.executemany(
            """INSERT INTO duty_units (org_id, unit_code, crew, kind, label,
                                       designation, vehicle_no, section,
                                       shift_sections, sort_order)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s)
               ON CONFLICT (org_id, unit_code) DO UPDATE
                   SET crew = EXCLUDED.crew, kind = EXCLUDED.kind,
                       label = EXCLUDED.label, designation = EXCLUDED.designation,
                       vehicle_no = EXCLUDED.vehicle_no, section = EXCLUDED.section,
                       shift_sections = EXCLUDED.shift_sections,
                       sort_order = EXCLUDED.sort_order,
                       is_active = TRUE, updated_at = NOW()""", unit_rows)
        cur.execute(
            """UPDATE duty_units SET is_active = FALSE, updated_at = NOW()
                WHERE org_id = %s AND is_active AND NOT (unit_code = ANY(%s))""",
            (org_id, [r[1] for r in unit_rows]))

        cur.executemany(
            """INSERT INTO persons (org_id, emp_code, name, designation, section,
                                    crew, unit_code, seat, phone, phone_alt, sort_order)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (org_id, emp_code) DO UPDATE
                   SET name = EXCLUDED.name, designation = EXCLUDED.designation,
                       section = EXCLUDED.section, crew = EXCLUDED.crew,
                       unit_code = EXCLUDED.unit_code, seat = EXCLUDED.seat,
                       -- a number typed straight into the database is kept:
                       -- the roster file has none for the DVC staff, and a
                       -- sync must not wipe what somebody filled in
                       phone = CASE WHEN EXCLUDED.phone <> '' THEN EXCLUDED.phone
                                    ELSE persons.phone END,
                       phone_alt = CASE WHEN EXCLUDED.phone_alt <> ''
                                        THEN EXCLUDED.phone_alt
                                        ELSE persons.phone_alt END,
                       sort_order = EXCLUDED.sort_order,
                       is_active = TRUE, updated_at = NOW()""", person_rows)
        cur.execute(
            """UPDATE persons SET is_active = FALSE, updated_at = NOW()
                WHERE org_id = %s AND is_active AND NOT (emp_code = ANY(%s))""",
            (org_id, [r[1] for r in person_rows]))

        cur.execute("DELETE FROM duty_unit_aliases WHERE org_id = %s", (org_id,))
        cur.executemany(
            "INSERT INTO duty_unit_aliases (org_id, alias, unit_code) VALUES (%s,%s,%s)",
            [(org_id, a, c) for a, c in aliases.items()])

    return {
        "units": len(unit_rows),
        "people": len(person_rows),
        "aliases": len(aliases),
        "ambiguous_aliases": sorted(ambiguous),
        "retired": retired(org_id),
    }


def registered(org_id: str) -> dict:
    """How many units and people are on the books, by crew."""
    rows = db.query(
        """SELECT u.crew, COUNT(*) AS units,
                  (SELECT COUNT(*) FROM persons p
                    WHERE p.org_id = u.org_id AND p.crew = u.crew AND p.is_active) AS people
             FROM duty_units u
            WHERE u.org_id = %s AND u.is_active
            GROUP BY u.crew, u.org_id ORDER BY u.crew""", (org_id,))
    return {
        "units": sum(r["units"] for r in rows),
        "crews": [dict(r) for r in rows],
        "retired": retired(org_id),
    }


def retired(org_id: str) -> dict:
    row = db.one(
        """SELECT (SELECT COUNT(*) FROM duty_units WHERE org_id = %s AND NOT is_active) AS units,
                  (SELECT COUNT(*) FROM persons    WHERE org_id = %s AND NOT is_active) AS people""",
        (org_id, org_id)) or {}
    return {"units": row.get("units") or 0, "people": row.get("people") or 0}


def units(org_id: str, crew: str = "") -> list[dict]:
    sql = """SELECT u.unit_code, u.crew, u.kind, u.label, u.designation,
                    u.vehicle_no, u.section, u.shift_sections, u.sort_order,
                    u.is_active,
                    (SELECT COALESCE(array_agg(a.alias ORDER BY a.alias), '{}')
                       FROM duty_unit_aliases a
                      WHERE a.org_id = u.org_id AND a.unit_code = u.unit_code) AS aliases,
                    COALESCE(json_agg(json_build_object(
                        'emp_code', p.emp_code, 'name', p.name, 'seat', p.seat,
                        'designation', p.designation,
                        'phone', p.phone, 'phone_alt', p.phone_alt)
                        ORDER BY p.seat) FILTER (WHERE p.id IS NOT NULL), '[]') AS people
               FROM duty_units u
               LEFT JOIN persons p ON p.org_id = u.org_id
                                  AND p.unit_code = u.unit_code AND p.is_active
              WHERE u.org_id = %s /*crew*/
              GROUP BY u.id, u.unit_code, u.crew, u.kind, u.label, u.designation,
                       u.vehicle_no, u.section, u.shift_sections, u.sort_order,
                       u.is_active
              ORDER BY u.crew, u.sort_order, u.unit_code"""
    params: tuple = (org_id,)
    if crew:
        sql, params = sql.replace("/*crew*/", "AND u.crew = %s"), (org_id, crew)
    return [dict(r) for r in db.query(sql, params)]


def people(org_id: str, crew: str = "") -> list[dict]:
    """The manpower register: name, designation, employee id, phone."""
    sql = """SELECT emp_code, name, designation, section, crew, phone, phone_alt,
                    unit_code, seat, is_active
               FROM persons WHERE org_id = %s /*crew*/
              ORDER BY crew, sort_order, seat, name"""
    params: tuple = (org_id,)
    if crew:
        sql, params = sql.replace("/*crew*/", "AND crew = %s"), (org_id, crew)
    return [dict(r) for r in db.query(sql, params)]


# ── reading the roster ───────────────────────────────────────────────────────

def days(org_id: str, date_from: str, date_to: str) -> dict[str, dict[str, str]]:
    """{ "2026-12-11": { "1000094": "A", "VH-3111": "B", ... }, ... }."""
    start, end = _day(date_from, "The start date"), _day(date_to, "The end date")
    if end < start:
        start, end = end, start
    if (end - start).days > MAX_RANGE_DAYS:
        raise RosterError(f"Ask for at most {MAX_RANGE_DAYS} days at a time.")

    rows = db.query(
        """SELECT duty_date, unit_code, shift
             FROM roster_days
            WHERE org_id = %s AND duty_date BETWEEN %s AND %s
            ORDER BY duty_date, unit_code""",
        (org_id, start, end))

    table: dict[str, dict[str, str]] = {}
    for r in rows:
        table.setdefault(r["duty_date"].isoformat(), {})[r["unit_code"]] = r["shift"]
    return table


def coverage(org_id: str) -> dict:
    """What the administrator needs to answer "is the roster loaded?"."""
    row = db.one(
        """SELECT COUNT(*)                  AS cells,
                  COUNT(DISTINCT unit_code) AS people,
                  COUNT(DISTINCT duty_date) AS dates,
                  MIN(duty_date)            AS first_date,
                  MAX(duty_date)            AS last_date
             FROM roster_days WHERE org_id = %s""", (org_id,)) or {}
    today = dt.date.today()
    ahead = db.one(
        """SELECT COUNT(DISTINCT duty_date) AS n FROM roster_days
            WHERE org_id = %s AND duty_date >= %s""", (org_id, today)) or {}
    crews = db.query(
        """SELECT u.crew, COUNT(DISTINCT d.unit_code) AS units,
                  COUNT(*) AS cells, MAX(d.duty_date) AS last_date
             FROM roster_days d
             JOIN duty_units u ON u.org_id = d.org_id AND u.unit_code = d.unit_code
            WHERE d.org_id = %s GROUP BY u.crew ORDER BY u.crew""", (org_id,))
    return {
        "cells": row.get("cells") or 0,
        "people": row.get("people") or 0,
        "dates": row.get("dates") or 0,
        "first_date": row["first_date"].isoformat() if row.get("first_date") else None,
        "last_date": row["last_date"].isoformat() if row.get("last_date") else None,
        # the number that actually matters: how far forward the roster still runs
        "days_ahead": ahead.get("n") or 0,
        "crews": [{"crew": c["crew"], "units": c["units"], "cells": c["cells"],
                   "last_date": c["last_date"].isoformat() if c["last_date"] else None}
                  for c in crews],
    }


def uploads(org_id: str, limit: int = 10) -> list[dict]:
    rows = db.query(
        """SELECT id, uploaded_by_username, filename, mode, date_from, date_to,
                  cells, people, skipped, note, created_at
             FROM roster_uploads WHERE org_id = %s
            ORDER BY created_at DESC LIMIT %s""", (org_id, max(1, min(limit, 50))))
    out = []
    for r in rows:
        d = dict(r)
        d["id"] = str(d["id"])
        d["date_from"] = d["date_from"].isoformat() if d["date_from"] else None
        d["date_to"] = d["date_to"].isoformat() if d["date_to"] else None
        d["created_at"] = d["created_at"].isoformat() if d["created_at"] else None
        out.append(d)
    return out


# ── writing the roster ───────────────────────────────────────────────────────

def _resolver(org_id: str) -> dict[str, str]:
    """alias (squeezed) -> unit_code, for everything registered in this org."""
    return {r["alias"]: r["unit_code"] for r in db.query(
        "SELECT alias, unit_code FROM duty_unit_aliases WHERE org_id = %s", (org_id,))}


def _clean(rows: Iterable[dict], known: dict[str, str]) -> tuple[list[tuple], dict]:
    """Validate the cells and split off what could not be used.

    Returns the rows to write plus a report of what was dropped, which the
    administrator is shown. Dropping quietly is the one thing not to do: a
    roster with a mistyped employee id would silently lose that person's
    shifts, and nobody would find out until someone was marked absent.
    """
    # keyed on (date, unit_code), so the same cell appearing twice in a sheet
    # resolves to the last one rather than fighting in the insert
    out: dict[tuple[str, str], tuple] = {}
    unknown: dict[str, int] = {}
    bad_shift: dict[str, int] = {}
    bad_date = 0
    blank = 0

    for row in rows:
        if not isinstance(row, dict):
            continue
        raw_code = row.get("unit_code") or row.get("emp_code") or row.get("id")
        code = squeeze(raw_code)
        date = normalise_date(row.get("date") or row.get("duty_date"))
        raw = row.get("shift")
        shift = normalise_shift(raw)

        if not date:
            bad_date += 1
            continue
        if not code:
            blank += 1
            continue
        if shift is None:
            text = str(raw or "").strip()
            if text:
                bad_shift[text[:20]] = bad_shift.get(text[:20], 0) + 1
            else:
                blank += 1
            continue
        unit = known.get(code)
        if not unit:
            unknown[code] = unknown.get(code, 0) + 1
            continue

        out[(date, unit)] = (date, unit, shift)

    report = {
        "unknown_employees": sorted(unknown.keys()),
        "unknown_cells": sum(unknown.values()),
        "unreadable_shifts": bad_shift,
        "undated_rows": bad_date,
        "blank_cells": blank,
    }
    return list(out.values()), report


def upload(org_id: str, user: dict, rows: list[dict], *, mode: str = "merge",
           filename: str = "", note: str = "", source: str = "upload") -> dict:
    """Write a roster sheet.

    mode "merge"   — each uploaded cell overwrites that one cell, nothing else
         "replace" — every existing cell between the uploaded sheet's first and
                     last date is cleared first, so a corrected sheet does not
                     leave yesterday's mistakes behind
    """
    if not isinstance(rows, list) or not rows:
        raise RosterError("That file produced no roster rows.")
    if len(rows) > MAX_CELLS:
        raise RosterError(
            f"That is {len(rows):,} cells — more than one roster upload should hold.")
    if mode not in ("merge", "replace"):
        raise RosterError("mode must be 'merge' or 'replace'.")

    known = _resolver(org_id)
    if not known:
        raise RosterError(
            "Nobody is registered yet. Press “Sync people to database” first, so "
            "the ids in the sheet have a person or a vehicle to attach to.")

    cells, report = _clean(rows, known)
    if not cells:
        raise RosterError(
            "None of those cells could be used. Check that the ids in the sheet "
            "match the employee ids or vehicle numbers in the roster, and that "
            "the shift codes are A, B, C, G.S or OFF.")

    dates = sorted({c[0] for c in cells})
    first, last = dates[0], dates[-1]
    people_count = len({c[1] for c in cells})

    with db.transaction() as cur:
        cur.execute(
            """INSERT INTO roster_uploads
                   (org_id, uploaded_by, uploaded_by_username, filename, mode,
                    date_from, date_to, cells, people, skipped, note)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s)
               RETURNING id""",
            (org_id, user.get("id"), user.get("username") or "", filename[:200],
             mode, first, last, len(cells), people_count,
             json.dumps(report), note[:300]))
        upload_id = str(cur.fetchone()["id"])

        if mode == "replace":
            cur.execute(
                "DELETE FROM roster_days WHERE org_id = %s AND duty_date BETWEEN %s AND %s",
                (org_id, first, last))

        cur.executemany(
            """INSERT INTO roster_days
                   (org_id, duty_date, unit_code, shift, source, upload_id, updated_by)
               VALUES (%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (org_id, duty_date, unit_code) DO UPDATE
                   SET shift      = EXCLUDED.shift,
                       source     = EXCLUDED.source,
                       upload_id  = EXCLUDED.upload_id,
                       updated_by = EXCLUDED.updated_by,
                       updated_at = NOW()""",
            [(org_id, c[0], c[1], c[2], source, upload_id, user.get("id"))
             for c in cells])

    return {
        "upload_id": upload_id,
        "mode": mode,
        "cells": len(cells),
        "people": people_count,
        "dates": len(dates),
        "date_from": first,
        "date_to": last,
        "skipped": report,
        "coverage": coverage(org_id),
    }


def swap(org_id: str, a: str, b: str, user: dict,
         date_from: str = "", date_to: str = "") -> dict:
    """Give unit A's shifts to unit B and B's to A.

    Two vehicles that have traded their rosters between themselves is the
    commonest amendment of all, and it is the one thing the old
    roster-in-a-JS-file could not do without re-typing a 96-day sheet.
    """
    known = _resolver(org_id)
    ua, ub = known.get(squeeze(a)), known.get(squeeze(b))
    if not ua or not ub:
        missing = a if not ua else b
        raise RosterError(f"{missing} is not registered — check the id or the vehicle number.")
    if ua == ub:
        raise RosterError("Those are the same unit.")

    start = _day(date_from, "The start date") if date_from else dt.date(1, 1, 1)
    end = _day(date_to, "The end date") if date_to else dt.date(9999, 12, 31)
    if end < start:
        start, end = end, start

    rows = db.query(
        """SELECT duty_date, unit_code, shift FROM roster_days
            WHERE org_id = %s AND unit_code IN (%s, %s)
              AND duty_date BETWEEN %s AND %s""", (org_id, ua, ub, start, end))
    held: dict[str, dict[str, str]] = {ua: {}, ub: {}}
    for r in rows:
        held[r["unit_code"]][r["duty_date"].isoformat()] = r["shift"]

    # the shifts change hands; the unit codes, the names and the phone numbers
    # all stay exactly where they were
    writes, drops = [], []
    for date in sorted(set(held[ua]) | set(held[ub])):
        for mine, theirs in ((ua, ub), (ub, ua)):
            shift = held[theirs].get(date)
            if shift is None:
                drops.append((org_id, date, mine))
            elif held[mine].get(date) != shift:
                writes.append((org_id, date, mine, shift, user.get("id")))

    with db.transaction() as cur:
        if drops:
            cur.executemany(
                """DELETE FROM roster_days
                    WHERE org_id = %s AND duty_date = %s AND unit_code = %s""", drops)
        if writes:
            cur.executemany(
                """INSERT INTO roster_days
                       (org_id, duty_date, unit_code, shift, source, updated_by)
                   VALUES (%s,%s,%s,%s,'manual',%s)
                   ON CONFLICT (org_id, duty_date, unit_code) DO UPDATE
                       SET shift = EXCLUDED.shift, source = 'manual',
                           updated_by = EXCLUDED.updated_by, updated_at = NOW()""",
                writes)
    moved = len(writes) + len(drops)
    return {"swapped": [ua, ub], "cells": moved,
            "date_from": start.isoformat() if date_from else None,
            "date_to": end.isoformat() if date_to else None}


def clear(org_id: str, date_from: str, date_to: str) -> dict:
    """Drop every roster cell in a date range. Used to undo a wrong upload."""
    start, end = _day(date_from, "The start date"), _day(date_to, "The end date")
    if end < start:
        start, end = end, start
    before = db.one(
        """SELECT COUNT(*) AS n FROM roster_days
            WHERE org_id = %s AND duty_date BETWEEN %s AND %s""",
        (org_id, start, end)) or {}
    db.execute(
        "DELETE FROM roster_days WHERE org_id = %s AND duty_date BETWEEN %s AND %s",
        (org_id, start, end))
    return {"removed": before.get("n") or 0,
            "date_from": start.isoformat(), "date_to": end.isoformat(),
            "coverage": coverage(org_id)}
