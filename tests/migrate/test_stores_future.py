import shutil
import sqlite3
import sys
from contextlib import closing

from stores_fixture import Lab


CASES = (
    ("jobs", "UPDATE jobs_v2_schema_version SET version = version + 1 WHERE id = 1"),
    ("proxy", "PRAGMA user_version = 18"),
    ("sessions", "UPDATE schema_version SET version = version + 1 WHERE id = 1"),
)


def main(binary):
    for kind, bump_version in CASES:
        with Lab(binary) as lab:
            lab.init(kind)
            current = lab.check(kind)
            assert current.returncode == 0, (kind, current)

            future = lab.root / f"{kind}-future.sqlite3"
            shutil.copyfile(lab.path, future)
            future.chmod(0o600)
            with closing(sqlite3.connect(future)) as db, db:
                change = db.execute(bump_version)
                if kind != "proxy":
                    assert change.rowcount == 1, kind

            before = future.read_bytes()
            result = lab.cli("db", "check", kind, str(future))
            assert result.returncode != 0, (kind, result)
            assert future.read_bytes() == before, f"db check modified the future {kind} database"


if __name__ == "__main__":
    main(sys.argv[1])
