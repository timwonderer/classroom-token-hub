"""Read-only aggregate comparison. Incomplete inventory grants no deletion authority."""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def find_orphans(summaries, existing_user_ids):
    """The tenant entries whose user id names no existing principal."""
    from app.utils.user_ids import parse_passkey_external_id
    return [
        s for s in summaries
        if parse_passkey_external_id(s.user_id) not in existing_user_ids
    ]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.parse_args(argv)

    from app import app
    from app.extensions import db
    from app.models import User
    from app.utils.passwordless_client import get_passwordless_client

    with app.app_context():
        client = get_passwordless_client()
        summaries = client.get_users()
        existing = {str(uid) for (uid,) in db.session.query(User.id).all()}
        orphans = find_orphans(summaries, existing)

        print(f"passwordless.dev users: {len(summaries)}; naming no current principal: {len(orphans)}")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
