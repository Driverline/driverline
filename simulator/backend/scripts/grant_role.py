"""Grant a simulator role to an existing user.

Usage (from simulator/backend):
  .venv/bin/python scripts/grant_role.py --provider tradelens --subject 42 --role admin
  .venv/bin/python scripts/grant_role.py --email user@example.com --role instructor
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select  # noqa: E402

from app import models  # noqa: E402
from app.db import SessionLocal  # noqa: E402

ALLOWED_ROLES = {"student", "trader", "instructor", "admin"}


def main() -> int:
    parser = argparse.ArgumentParser(description="Grant a role to a simulator user.")
    parser.add_argument("--provider", default="tradelens")
    parser.add_argument("--subject", help="External subject (for example the TradeLens user id).")
    parser.add_argument("--email", help="User email, when stored on the simulator user.")
    parser.add_argument("--role", required=True, choices=sorted(ALLOWED_ROLES))
    args = parser.parse_args()
    if not args.subject and not args.email:
        parser.error("Pass --subject or --email.")

    with SessionLocal() as db:
        query = select(models.SimUser).where(models.SimUser.provider == args.provider)
        if args.subject:
            query = query.where(models.SimUser.external_subject == args.subject)
        if args.email:
            query = query.where(models.SimUser.email == args.email)
        users = list(db.scalars(query))
        if len(users) != 1:
            print(f"Expected one user, found {len(users)}. The user must sign in once first.", file=sys.stderr)
            return 1
        user = users[0]
        existing = db.scalar(
            select(models.SimUserRole).where(
                models.SimUserRole.user_id == user.id, models.SimUserRole.role == args.role
            )
        )
        if existing is None:
            db.add(models.SimUserRole(user_id=user.id, role=args.role))
        db.add(
            models.SimAuditEvent(
                actor_id=None,
                action="role.granted",
                entity_type="sim_user",
                entity_id=user.id,
                meta={"role": args.role, "source": "cli"},
            )
        )
        db.commit()
        print(f"Granted {args.role} to user {user.id} ({user.display_name or user.external_subject}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
