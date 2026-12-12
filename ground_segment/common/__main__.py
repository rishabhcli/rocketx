"""python -m ground_segment.common  -> create tables and seed the DB named by DB_URL (idempotent)."""
import sys

from . import config, db


def main() -> int:
    eng = db.make_engine(config.db_url())
    db.bootstrap(eng)
    from sqlalchemy import inspect
    n = len(inspect(eng).get_table_names())
    print(f"bootstrapped {eng.dialect.name}: {n} tables")
    return 0 if n == 59 else 1


if __name__ == "__main__":
    sys.exit(main())
