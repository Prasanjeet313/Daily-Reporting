"""
Command-line administration for things there is deliberately no web page for.

The first super admin has to be made here: granting that role through the web
would mean an endpoint that hands out ownership of the product, which is not a
thing worth having. After that, the owner console at /super does the day-to-day
work.

It talks to whatever DATABASE_URL points at, so running it on this machine with
the production .env changes production — which is also how you fix a locked-out
owner on Render's free plan, where there is no shell.

    python manage.py list-orgs
    python manage.py grant-superadmin --org dvc-tubed-coal-mines --user PK313
    python manage.py revoke-superadmin --org dvc-tubed-coal-mines --user PK313
    python manage.py set-access --org dvc-tubed-coal-mines --trial-until 2026-12-31
    python manage.py set-access --org acme --plan-until 2027-03-31 --plan yearly
    python manage.py set-access --org acme --clear-trial --note "moved to paid"

Dates are read as end of that day, India time: --trial-until 2026-12-31 means
access works all through 31 December and stops at 2027-01-01 00:00 IST.
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys

from app import db, service

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def end_of_day_ist(value: str) -> dt.datetime:
    """'2026-12-31' -> 2027-01-01 00:00 IST, i.e. the instant access stops."""
    try:
        day = dt.date.fromisoformat(value)
    except ValueError:
        raise SystemExit(f"'{value}' is not a date - use YYYY-MM-DD")
    return dt.datetime.combine(day, dt.time(0, 0), IST) + dt.timedelta(days=1)


def find_user(org_slug: str, username: str) -> dict:
    org = service.get_org_by_slug(org_slug)
    if not org:
        raise SystemExit(f"no organisation with code '{org_slug}'")
    row = db.one(
        "SELECT id, username, role, full_name FROM users "
        "WHERE org_id = %s AND lower(username) = lower(%s)",
        (org["id"], username),
    )
    if not row:
        raise SystemExit(f"no user '{username}' in '{org_slug}'")
    return dict(row)


def show(org: dict) -> None:
    state = service.access_state(org)
    trial = org["trial_ends_at"].astimezone(IST).strftime("%Y-%m-%d %H:%M IST") if org["trial_ends_at"] else "not set"
    plan = org["plan_ends_at"].astimezone(IST).strftime("%Y-%m-%d %H:%M IST") if org["plan_ends_at"] else "not set"
    print(f"  {org['slug']:<28} {'ACTIVE' if state['active'] else 'LAPSED':<7} "
          f"via {state['reason']:<13} {state['days_left']:>4}d left")
    print(f"  {'':<28} trial ends {trial}    plan ends {plan}  ({org['plan_code'] or 'no plan'})")


# ─────────────────────────────── commands ────────────────────────────────────

def cmd_list_orgs(args) -> None:
    orgs = db.query("SELECT * FROM organisations ORDER BY created_at")
    if not orgs:
        print("no organisations yet")
        return
    print(f"{len(orgs)} organisation(s):\n")
    for row in orgs:
        show(dict(row))
        print()


def cmd_grant(args) -> None:
    user = find_user(args.org, args.user)
    if user["role"] == "superadmin":
        print(f"{user['username']} is already a super admin")
        return
    db.execute("UPDATE users SET role = 'superadmin' WHERE id = %s", (user["id"],))
    print(f"{user['username']} ({user['full_name'] or 'no name'}) is now a super admin "
          f"(was '{user['role']}')")
    print("They sign in at /admin as usual; the owner console is at /super.")


def cmd_revoke(args) -> None:
    user = find_user(args.org, args.user)
    if user["role"] != "superadmin":
        print(f"{user['username']} is not a super admin (role '{user['role']}')")
        return
    remaining = db.one("SELECT count(*) AS c FROM users WHERE role = 'superadmin'")["c"]
    if remaining <= 1 and not args.force:
        raise SystemExit(
            "this is the only super admin — nobody could grant access by hand "
            "afterwards. Re-run with --force if you mean it."
        )
    db.execute("UPDATE users SET role = 'admin' WHERE id = %s", (user["id"],))
    print(f"{user['username']} is now an ordinary admin")


def cmd_set_access(args) -> None:
    org = service.get_org_by_slug(args.org)
    if not org:
        raise SystemExit(f"no organisation with code '{args.org}'")

    changes: dict = {}
    if args.trial_until:
        changes["trial_ends_at"] = end_of_day_ist(args.trial_until)
    if args.clear_trial:
        changes["trial_ends_at"] = None
    if args.plan_until:
        changes["plan_ends_at"] = end_of_day_ist(args.plan_until)
    if args.clear_plan:
        changes["plan_ends_at"] = None
    if args.plan:
        changes["plan_code"] = args.plan
    if not changes:
        raise SystemExit("nothing to change - see --help")

    actor = {"id": None, "username": f"cli:{args.by}"} if args.by else {"id": None, "username": "cli"}
    print("before:")
    show(org)
    updated = service.set_access(str(org["id"]), changes, actor=actor, note=args.note)
    print("\nafter:")
    show(updated)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Administration for Tubed Reporting.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list-orgs", help="every organisation and its access state"
                   ).set_defaults(func=cmd_list_orgs)

    for name, func, help_text in (
        ("grant-superadmin", cmd_grant, "make a user the product owner"),
        ("revoke-superadmin", cmd_revoke, "take the owner role away again"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--org", required=True, help="organisation code (slug)")
        p.add_argument("--user", required=True, help="username within that organisation")
        if name == "revoke-superadmin":
            p.add_argument("--force", action="store_true",
                           help="allow removing the last super admin")
        p.set_defaults(func=func)

    p = sub.add_parser("set-access", help="set an organisation's trial / plan dates")
    p.add_argument("--org", required=True, help="organisation code (slug)")
    p.add_argument("--trial-until", metavar="YYYY-MM-DD",
                   help="trial works through this day (IST)")
    p.add_argument("--plan-until", metavar="YYYY-MM-DD",
                   help="paid access works through this day (IST)")
    p.add_argument("--plan", help="plan code to record, e.g. monthly or yearly")
    p.add_argument("--clear-trial", action="store_true", help="remove the trial date")
    p.add_argument("--clear-plan", action="store_true", help="remove the plan date")
    p.add_argument("--note", default="", help="why — stored in the audit trail")
    p.add_argument("--by", default="", help="your name, for the audit trail")
    p.set_defaults(func=cmd_set_access)

    args = parser.parse_args()
    try:
        args.func(args)
    finally:
        db.close_pool()
    return 0


if __name__ == "__main__":
    sys.exit(main())
