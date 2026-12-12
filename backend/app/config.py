"""
Settings and the subscription plan catalogue.

Everything here is driven by environment variables so prices, trial length and
feature lists can be changed on Render without touching code.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, asdict
from typing import Optional

from dotenv import load_dotenv

load_dotenv()


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def _env_int(name: str, default: int) -> int:
    raw = _env(name)
    try:
        return int(float(raw)) if raw else default
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = _env(name)
    try:
        return float(raw) if raw else default
    except ValueError:
        return default


def _env_list(name: str, default: list[str]) -> list[str]:
    raw = _env(name)
    return [x.strip() for x in raw.split(",") if x.strip()] if raw else list(default)


# ─────────────────────────── core settings ───────────────────────────────────

DATABASE_URL = _env("DATABASE_URL")
JWT_SECRET = _env("JWT_SECRET", "dev-only-change-me")
JWT_ALGORITHM = "HS256"
JWT_TTL_HOURS = _env_int("JWT_TTL_HOURS", 12)

# Where the browser app is served from (Vercel). Used for CORS.
CORS_ORIGINS = _env_list(
    "CORS_ORIGINS",
    ["http://localhost:5173", "http://localhost:8000", "http://127.0.0.1:5500"],
)

APP_NAME = _env("APP_NAME", "Tubed Reporting")
TRIAL_DAYS = _env_int("TRIAL_DAYS", 14)

# How many employee accounts an organisation may hold (0 = unlimited).
MAX_USERS_PER_ORG = _env_int("MAX_USERS_PER_ORG", 0)

# Postgres connection pool size (keep small on Render free / Supabase pooler).
DB_POOL_SIZE = _env_int("DB_POOL_SIZE", 4)


# ─────────────────────────── features ────────────────────────────────────────
# What a signed-in employee can reach. Admin-only areas are listed separately so
# the split is visible in one place.

USER_FEATURES: list[str] = _env_list(
    "USER_FEATURES",
    ["attendance", "manpower_intimation", "shift_report", "telephone_directory"],
)

FEATURE_LABELS = {
    "attendance": "Shift Attendance",
    "manpower_intimation": "Manpower Intimation",
    "shift_report": "Daily Shift Report",
    "telephone_directory": "Telephone Directory",
    # reserved for the reporting dashboards that come once shift data is stored
    "dashboards": "Summary Dashboards (daily / weekly / monthly)",
}

ADMIN_FEATURES: list[str] = _env_list("ADMIN_FEATURES", ["dashboards"])


# ─────────────────────────── saved records ───────────────────────────────────
# Every stored report kind: which feature may write it, and what identifies one
# record. attendance and the two shift reports are per date + shift; manpower is
# a whole-day grid per crew, so it is per date + crew.

@dataclass(frozen=True)
class ReportKind:
    key: str
    label: str
    feature: str
    uses_shift: bool
    uses_crew: bool
    # Manpower is not written any more: the sheet is a view of the duty roster,
    # so storing a copy of it per day duplicated the roster and aged badly the
    # moment the roster was corrected. Records already saved stay readable; the
    # roster itself now lives in roster_days.
    savable: bool = True


REPORT_KINDS: dict[str, ReportKind] = {
    k.key: k for k in (
        ReportKind("attendance", "Shift Attendance", "attendance", True, False),
        ReportKind("manpower", "Manpower Intimation", "manpower_intimation", False, True,
                   savable=False),
        ReportKind("shift_operations", "Daily Shift Operations Report", "shift_report", True, False),
        ReportKind("shift_production", "Daily Shift Production Report", "shift_report", True, False),
    )
}

# Shift codes the attendance sheet offers; the shift reports use A/B/C only.
SHIFT_CODES = _env_list("SHIFT_CODES", ["A", "B", "C", "G.S"])

# Crews the manpower report covers. These must match the crew ids in
# frontend/roster-config.js — add one here when a crew is added there.
CREW_CODES = _env_list("CREW_CODES", ["dvc", "home-guards", "drivers"])

# A record entered more than this long after its shift is flagged "late".
LATE_AFTER_HOURS = _env_int("LATE_AFTER_HOURS", 48)


# ─────────────────────────── plans ───────────────────────────────────────────

USD_INR_RATE = _env_float("USD_INR_RATE", 89.0)


@dataclass(frozen=True)
class Plan:
    code: str
    name: str
    months: int
    days: int
    usd: float
    inr: int                 # whole rupees, what the customer is actually charged

    @property
    def inr_paise(self) -> int:
        return int(round(self.inr * 100))

    def public(self, baseline_month_inr: Optional[int] = None) -> dict:
        out = asdict(self)
        out["inr_paise"] = self.inr_paise
        out["per_month_inr"] = int(round(self.inr / self.months)) if self.months else self.inr
        if baseline_month_inr and self.months > 1:
            full = baseline_month_inr * self.months
            out["savings_pct"] = max(0, int(round((full - self.inr) / full * 100)))
        else:
            out["savings_pct"] = 0
        return out


# Defaults follow the published USD prices; the INR figure is what Razorpay
# charges, so it is a round number near usd * USD_INR_RATE rather than a raw
# conversion. Override any of them per environment.
_PLAN_DEFAULTS = [
    # code,        name,         months, days, usd,   inr
    ("monthly",    "Monthly",         1,   30,  49.0,  4399),
    ("quarterly",  "3 Months",        3,   90, 129.0, 11499),
    ("halfyearly", "6 Months",        6,  180, 239.0, 21299),
    ("yearly",     "1 Year",         12,  365, 449.0, 39999),
]


def _plan_from_env(code: str, name: str, months: int, days: int, usd: float, inr: int) -> Plan:
    key = code.upper()
    usd_v = _env_float(f"PLAN_{key}_USD", usd)
    inr_v = _env_int(f"PLAN_{key}_INR", 0)
    if not inr_v:
        # no explicit rupee price: convert and round up to the nearest 99
        raw = usd_v * USD_INR_RATE
        inr_v = int((raw // 100) * 100 + 99) if raw > 100 else int(round(raw))
    return Plan(
        code=code,
        name=_env(f"PLAN_{key}_NAME", name),
        months=months,
        days=_env_int(f"PLAN_{key}_DAYS", days),
        usd=usd_v,
        inr=inr_v,
    )


PLANS: dict[str, Plan] = {
    code: _plan_from_env(code, name, months, days, usd, inr)
    for code, name, months, days, usd, inr in _PLAN_DEFAULTS
}

# Plans that may be bought, in display order. Drop one by leaving it out.
ENABLED_PLANS: list[str] = _env_list("ENABLED_PLANS", [p[0] for p in _PLAN_DEFAULTS])


def plan_catalogue() -> list[dict]:
    baseline = PLANS["monthly"].inr if "monthly" in PLANS else None
    return [PLANS[c].public(baseline) for c in ENABLED_PLANS if c in PLANS]


def get_plan(code: str) -> Optional[Plan]:
    return PLANS.get(code) if code in ENABLED_PLANS else None
