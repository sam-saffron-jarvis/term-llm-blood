#!/usr/bin/env python3
"""POST/DELETE /v1/push/subscribe and POST /v1/push/presence: auth, validation, upsert, CAS document rotation, and delete triggers."""

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

from web_fixture import Web


def future_iso(seconds: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def main():
    binary = sys.argv[1]
    token = "push-secret"
    auth = {"Authorization": f"Bearer {token}"}
    jauth = {**auth, "Content-Type": "application/json"}

    # 1. With sessions.enabled: false, /v1/push/subscribe returns 503.
    w_ephem = Web(binary, "--token", token, auth=True)
    cfg0 = Path(w_ephem.env["TERM_LLM_CONFIG"])
    cfg0.write_text(cfg0.read_text() + "\nsessions:\n  enabled: false\n")
    with w_ephem:
        st, _, body = w_ephem.request(
            "POST",
            "/ui/v1/push/subscribe",
            json.dumps({"endpoint": "https://push.example/1", "keys": {"p256dh": "k", "auth": "a"}}).encode(),
            jauth,
        )
        assert st == 503, (st, body)

    # 2. With serve.web_push configured.
    vapid_pub = "BEl62iUYgUivxIkv69yViEuiBIa-Ib9-SkvMeAtA3LFgDzkrxZJjSgSnfckjBJuBkr3qBUYIHBQFLXYp5Nksh8U"
    vapid_priv = "UUxI4O8-FbRouAevSmBQ6o18hgE4nSG3qwvJTfKc-ls"
    want_key_id = hashlib.sha256(vapid_pub.encode("utf-8")).hexdigest()[:16]

    w = Web(binary, "--token", token, auth=True)
    w.env["XDG_DATA_HOME"] = str(w.home / ".local" / "share")
    cfg_path = Path(w.env["TERM_LLM_CONFIG"])
    cfg_path.write_text(
        cfg_path.read_text()
        + "\nserve:\n  web_push:\n"
        + f"    vapid_public_key: {vapid_pub}\n"
        + f"    vapid_private_key: {vapid_priv}\n"
        + "    subject: mailto:test@example.com\n"
    )
    with w:
        db_path = Path(w.env["XDG_DATA_HOME"]) / "term-llm" / "sessions.db"

        # Shell keeps push unadvertised while delivery is parked (no false promises to the browser).
        st, _, html = w.get("/ui/", headers=auth)
        assert st == 200 and b"TERM_LLM_PUSH_SUPPORTED=false" in html and b"TERM_LLM_VAPID_PUBLIC_KEY" not in html, st

        # Unauthorized denied without modifying DB.
        st, _, _ = w.request(
            "POST",
            "/ui/v1/push/subscribe",
            json.dumps({"endpoint": "https://push.example/unauth", "keys": {"p256dh": "k", "auth": "a"}}).encode(),
            {"Content-Type": "application/json"},
        )
        assert st == 401, st
        st, _, _ = w.request("POST", "/ui/v1/push/presence", b"{}", {"Content-Type": "application/json"})
        assert st == 401, st

        # Method & Content-Type checks.
        st, hdrs, _ = w.get("/ui/v1/push/subscribe", headers=auth)
        assert st == 405 and hdrs.get("allow") == "POST, DELETE", (st, hdrs)
        st, hdrs, _ = w.get("/ui/v1/push/presence", headers=auth)
        assert st == 405 and hdrs.get("allow") == "POST", (st, hdrs)
        st, _, _ = w.request("POST", "/ui/v1/push/subscribe", b"{}", {**auth, "Content-Type": "text/plain"})
        assert st == 415, st
        st, _, _ = w.request("POST", "/ui/v1/push/presence", b"{}", {**auth, "Content-Type": "text/plain"})
        assert st == 415, st

        # Subscribe validation errors.
        for bad in (
            {"endpoint": "https://push.example/missing-keys"},
            {"endpoint": "https://push.example/bad-kind", "client_kind": "tablet", "keys": {"p256dh": "k", "auth": "a"}},
        ):
            st, _, _ = w.request("POST", "/ui/v1/push/subscribe", json.dumps(bad).encode(), jauth)
            assert st == 400, (bad, st)
        st, _, _ = w.request("DELETE", "/ui/v1/push/subscribe", b"{}", jauth)
        assert st == 400, st

        # Create subscription (201) and upsert same endpoint preserving canonical ID.
        sub_req = {"endpoint": "https://push.example/sub-1", "keys": {"p256dh": "p256-key-1", "auth": "auth-1"}}
        st, _, body = w.request("POST", "/ui/v1/push/subscribe", json.dumps(sub_req).encode(), jauth)
        assert st == 201, (st, body)
        created = json.loads(body)
        sub_id = created["id"]
        assert sub_id and created["state"] == "active" and created["vapid_key_id"] == want_key_id, created

        sub_upd = {
            "endpoint": "https://push.example/sub-1",
            "client_kind": "app",
            "keys": {"p256dh": "p256-key-2", "auth": "auth-2"},
        }
        st, _, body = w.request("POST", "/ui/v1/push/subscribe", json.dumps(sub_upd).encode(), jauth)
        assert st == 201, (st, body)
        updated = json.loads(body)
        assert updated["id"] == sub_id and updated["state"] == "active", updated

        # Presence validation errors (400).
        base_pres = {
            "version": 2,
            "source": "/ui",
            "window_id": "window-12345678",
            "document_id": "document-aaaaaaaa",
            "subscription_id": sub_id,
            "sequence": 1,
            "active": True,
            "expires_at": future_iso(30),
        }
        for mutate, want_status, label in (
            ({"version": 1}, 400, "bad version"),
            ({"source": "/../evil"}, 400, "bad source"),
            ({"window_id": "short"}, 400, "short window_id"),
            ({"document_id": "bad/doc/id"}, 400, "bad document_id"),
            ({"sequence": 0}, 400, "zero sequence"),
            ({"expires_at": future_iso(-5)}, 409, "expired"),
            ({"expires_at": future_iso(120)}, 409, "too far"),
        ):
            payload = {**base_pres, **mutate}
            st, _, _ = w.request("POST", "/ui/v1/push/presence", json.dumps(payload).encode(), jauth)
            assert st == want_status, (label, st, want_status)

        # Unknown subscription_id -> 409 notification_origin_conflict.
        st, _, body = w.request(
            "POST",
            "/ui/v1/push/presence",
            json.dumps({**base_pres, "subscription_id": "no-such-sub"}).encode(),
            jauth,
        )
        assert st == 409 and json.loads(body)["error"]["type"] == "notification_origin_conflict", (st, body)

        # Valid presence heartbeat -> 200 {"ok": true, "version": 2}.
        st, _, body = w.request("POST", "/ui/v1/push/presence", json.dumps(base_pres).encode(), jauth)
        assert st == 200 and json.loads(body) == {"ok": True, "version": 2}, (st, body)

        # Reordered / duplicate sequence -> 409.
        st, _, _ = w.request("POST", "/ui/v1/push/presence", json.dumps(base_pres).encode(), jauth)
        assert st == 409, st

        # Live sibling document cannot steal active window without matching previous_document_id.
        clone = {**base_pres, "document_id": "document-clone111", "sequence": 1}
        st, _, _ = w.request("POST", "/ui/v1/push/presence", json.dumps(clone).encode(), jauth)
        assert st == 409, st
        wrong_cas = {**clone, "previous_document_id": "document-wrong999"}
        st, _, _ = w.request("POST", "/ui/v1/push/presence", json.dumps(wrong_cas).encode(), jauth)
        assert st == 409, st

        # Exact reload CAS succeeds and retires the old document.
        reload_doc = {**base_pres, "document_id": "document-bbbbbbbb", "previous_document_id": "document-aaaaaaaa", "sequence": 1}
        st, _, body = w.request("POST", "/ui/v1/push/presence", json.dumps(reload_doc).encode(), jauth)
        assert st == 200 and json.loads(body) == {"ok": True, "version": 2}, (st, body)

        # Retired old document cannot reclaim window even with higher sequence.
        st, _, _ = w.request("POST", "/ui/v1/push/presence", json.dumps({**base_pres, "sequence": 2}).encode(), jauth)
        assert st == 409, st

        # Going inactive allows a fresh document to take over without previous_document_id.
        st, _, _ = w.request(
            "POST",
            "/ui/v1/push/presence",
            json.dumps({**reload_doc, "sequence": 2, "active": False, "previous_document_id": ""}).encode(),
            jauth,
        )
        assert st == 200, st
        fresh = {**base_pres, "document_id": "document-cccccccc", "sequence": 1}
        st, _, _ = w.request("POST", "/ui/v1/push/presence", json.dumps(fresh).encode(), jauth)
        assert st == 200, st

        # DELETE subscription by ID removes subscription and presence row via trigger.
        st, _, body = w.request("DELETE", "/ui/v1/push/subscribe", json.dumps({"id": sub_id}).encode(), jauth)
        assert st == 200 and json.loads(body) == {"ok": True}, (st, body)

        # Presence for deleted subscription now returns 409.
        st, _, _ = w.request("POST", "/ui/v1/push/presence", json.dumps({**fresh, "sequence": 2}).encode(), jauth)
        assert st == 409, st

        # Verify SQLite has zero remaining subscriptions and zero presence rows.
        conn = sqlite3.connect(str(db_path))
        try:
            assert conn.execute("SELECT COUNT(*) FROM push_subscriptions").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM notification_presence").fetchone()[0] == 0
        finally:
            conn.close()

        # Legacy DELETE by endpoint also works.
        sub2_req = {"endpoint": "https://push.example/sub-legacy", "keys": {"p256dh": "k2", "auth": "a2"}}
        st, _, _ = w.request("POST", "/ui/v1/push/subscribe", json.dumps(sub2_req).encode(), jauth)
        assert st == 201, st
        st, _, body = w.request("DELETE", "/ui/v1/push/subscribe", json.dumps({"endpoint": "https://push.example/sub-legacy"}).encode(), jauth)
        assert st == 200 and json.loads(body) == {"ok": True}, (st, body)


if __name__ == "__main__":
    main()
