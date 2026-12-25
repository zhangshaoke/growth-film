"""Let media_decisions hold the owner's fourth decision, 'ok'. Safe to run again.

  uv run --no-project --python 3.12 python review/migrate_ok.py [path/to/index.db]

Everything happens in one transaction. If any row would be lost or changed, nothing is changed.
"""

import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

OLD_CHECK = "decision IN ('ban','no_ai','star')"
NEW_CHECK = "decision IN ('ban','no_ai','star','ok')"
OLD_TABLE = "media_decisions_before_ok"


class MigrationRefused(Exception):
    pass


def migrate(path):
    """Return (changed, rows before, rows after)."""
    uri = f"{Path(path).resolve().as_uri()}?mode=rw"
    with closing(sqlite3.connect(uri, uri=True, timeout=30, isolation_level=None)) as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            result = rebuild(db)
            db.execute("COMMIT")
            return result
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise


def rebuild(db):
    found = db.execute("SELECT type, sql FROM sqlite_master WHERE tbl_name = 'media_decisions' AND sql IS NOT NULL").fetchall()
    if [kind for kind, _ in found] != ["table"]:
        raise MigrationRefused("media_decisions is missing, or has an index or trigger this script does not know")
    sql = found[0][1]
    before = db.execute("SELECT count(*) FROM media_decisions").fetchone()[0]
    if NEW_CHECK in sql:
        return False, before, before
    if sql.count(OLD_CHECK) != 1:
        raise MigrationRefused("media_decisions does not have the expected CHECK")
    db.execute(f"ALTER TABLE media_decisions RENAME TO {OLD_TABLE}")
    db.execute(sql.replace(OLD_CHECK, NEW_CHECK))
    db.execute(f"INSERT INTO media_decisions SELECT * FROM {OLD_TABLE}")
    after = db.execute("SELECT count(*) FROM media_decisions").fetchone()[0]
    lost = db.execute(f"SELECT count(*) FROM (SELECT * FROM {OLD_TABLE} EXCEPT SELECT * FROM media_decisions)").fetchone()[0]
    if after != before or lost:
        raise MigrationRefused(f"rows would change: {before} before, {after} after, {lost} different")
    db.execute(f"DROP TABLE {OLD_TABLE}")
    return True, before, after


if __name__ == "__main__":
    default = Path(os.environ.get("GF_DATA", Path.home() / "Movies/growth-film")) / "index.db"
    try:
        changed, before, after = migrate(sys.argv[1] if len(sys.argv) > 1 else default)
    except (MigrationRefused, sqlite3.Error) as error:
        sys.exit(f"not migrated: {error}")
    print(f"{'migrated' if changed else 'already migrated'}: {before} rows before, {after} after")
