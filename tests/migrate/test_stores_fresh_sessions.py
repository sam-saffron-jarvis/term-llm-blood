import sqlite3
import sys
from contextlib import closing

from stores_fixture import Lab


def main():
    with Lab(sys.argv[1]) as l:
        l.init("sessions")
        with closing(sqlite3.connect(l.path.as_uri() + "?mode=ro", uri=True)) as db:
            assert db.execute("SELECT id, version FROM schema_version").fetchall() == [(1, 87)]
            tables = {name for (name,) in db.execute(
                "SELECT name FROM main.sqlite_schema WHERE type = 'table'"
            )}
            expected_tables = {
                "sessions", "messages", "metadata", "messages_fts", "projects",
                "session_branches", "session_plans", "session_provider_state",
                "session_workspace_grants", "session_pending_steering", "session_redo",
                "push_subscriptions", "completion_push_outbox",
            }
            assert expected_tables <= tables, expected_tables - tables
            private_tables = {name for name in tables if name.lower().startswith("blood_")}
            assert not private_tables, private_tables

            indexes = set(db.execute(
                "SELECT tbl_name, name FROM main.sqlite_schema WHERE type = 'index'"
            ))
            expected_indexes = {
                ("sessions", "idx_sessions_number"),
                ("sessions", "idx_sessions_updated_at"),
                ("sessions", "idx_sessions_project_activity"),
                ("sessions", "idx_sessions_sidebar_pin_activity"),
                ("messages", "idx_messages_session_sequence"),
                ("messages", "idx_messages_session_role"),
                ("messages", "idx_messages_client_message_id"),
                ("messages", "idx_messages_role_created_id"),
            }
            assert expected_indexes <= indexes, expected_indexes - indexes

        result = l.check("sessions")
        assert result.returncode == 0, (result.stdout, result.stderr)


if __name__ == "__main__":
    main()
