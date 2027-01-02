#!/usr/bin/env python3
"""End-to-end completion Web Push delivery against a local fake push server with real RFC 8291 decrypt & RFC 8292 VAPID verify."""

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import http.server
import json
from pathlib import Path
import sqlite3
import struct
import sys
import threading
import time

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from web_fixture import Web


def b64u_enc(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64u_dec(text: str) -> bytes:
    pad = "=" * ((4 - len(text) % 4) % 4)
    return base64.urlsafe_b64decode(text + pad)


def gen_p256_pair():
    priv = ec.generate_private_key(ec.SECP256R1())
    priv_bytes = priv.private_numbers().private_value.to_bytes(32, "big")
    pub_bytes = priv.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    return priv, priv_bytes, pub_bytes


def decrypt_aes128gcm(body: bytes, ua_priv: ec.EllipticCurvePrivateKey, ua_pub: bytes, auth_secret: bytes) -> bytes:
    assert len(body) > 86, len(body)
    salt = body[0:16]
    rs, idlen = struct.unpack(">IB", body[16:21])
    assert idlen == 65, idlen
    as_pub = body[21:86]
    ct = body[86:]
    assert rs >= len(body), (rs, len(body))

    peer = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_pub)
    shared = ua_priv.exchange(ec.ECDH(), peer)
    prk_key = hmac.new(auth_secret, shared, hashlib.sha256).digest()
    ikm = hmac.new(prk_key, b"WebPush: info\x00" + ua_pub + as_pub + b"\x01", hashlib.sha256).digest()
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    cek = hmac.new(prk, b"Content-Encoding: aes128gcm\x00\x01", hashlib.sha256).digest()[:16]
    nonce = hmac.new(prk, b"Content-Encoding: nonce\x00\x01", hashlib.sha256).digest()[:12]
    plain = AESGCM(cek).decrypt(nonce, ct, b"")
    # Strip trailing 0x00 padding and final 0x02 delimiter.
    idx = len(plain) - 1
    while idx > 0 and plain[idx] == 0:
        idx -= 1
    assert plain[idx] == 2, plain[idx:]
    return plain[:idx]


def verify_vapid_header(auth_header: str, vapid_pub_bytes: bytes, expected_aud: str):
    assert auth_header.startswith("vapid "), auth_header
    parts = dict(p.strip().split("=", 1) for p in auth_header[6:].split(","))
    assert parts["k"] == b64u_enc(vapid_pub_bytes), parts
    hdr_b64, claims_b64, sig_b64 = parts["t"].split(".")
    hdr = json.loads(b64u_dec(hdr_b64))
    claims = json.loads(b64u_dec(claims_b64))
    assert hdr.get("alg") == "ES256", hdr
    assert claims.get("aud") == expected_aud, (claims, expected_aud)
    assert claims.get("exp", 0) > time.time(), claims
    sig = b64u_dec(sig_b64)
    assert len(sig) == 64, len(sig)
    r = int.from_bytes(sig[:32], "big")
    s = int.from_bytes(sig[32:], "big")
    der_sig = utils.encode_dss_signature(r, s)
    pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), vapid_pub_bytes)
    pub.verify(der_sig, f"{hdr_b64}.{claims_b64}".encode("ascii"), ec.ECDSA(hashes.SHA256()))


class FakePushServer(http.server.HTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), FakePushHandler)
        self.received = []
        self.status_by_path = {}
        self.lock = threading.Lock()
        self.thread = threading.Thread(target=self.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.shutdown()
        self.server_close()
        self.thread.join(timeout=2)


class FakePushHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        with self.server.lock:
            status = self.server.status_by_path.get(self.path, 201)
            self.server.received.append({
                "path": self.path,
                "headers": {k.lower(): v for k, v in self.headers.items()},
                "body": body,
            })
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()


def future_iso(seconds: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def seed_outbox_item(db_path: Path, store_id: str, session_id: str, number: int, title: str,
                     event_id: str, turn_id: str, resp_id: str, sub_id: str, win_id: str, doc_id: str, seq: int):
    now_ms = int(time.time() * 1000)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "INSERT INTO sessions(id, number, provider, provider_key, model, name, summary, "
            "generated_short_title, generated_long_title, title_source, mode, origin, project_id, status, "
            "created_at, updated_at, last_message_at, transcript_rev) "
            "VALUES(?, ?, 'ollama', '', 'tiny', ?, '', ?, '', '', 'chat', 'web', '', 'active', "
            "'2026-01-02T00:00:00.000Z', '2026-01-02T00:00:00.000Z', '2026-01-02T00:00:00.000Z', 2)",
            (session_id, number, title, title),
        )
        conn.execute(
            "INSERT INTO session_attention(session_id, latest_attention_seq, response_id, run_epoch, outcome, "
            "started_rev, final_rev, terminal_at, seen_through_seq, seen_rev, seen_source, updated_at) "
            "VALUES(?, ?, ?, 1, 'completed', 0, 2, ?, 0, 0, '', ?)",
            (session_id, seq, resp_id, now_ms, now_ms),
        )
        conn.execute(
            "INSERT INTO notification_turns(turn_id, session_id, current_response_id, state, subscription_id, "
            "window_id, document_id, source, created_at) VALUES(?, ?, ?, 'settled', ?, ?, ?, '/ui', ?)",
            (turn_id, session_id, resp_id, sub_id, win_id, doc_id, now_ms),
        )
        conn.execute(
            "INSERT INTO completion_push_outbox(event_id, turn_id, response_id, subscription_id, window_id, document_id, "
            "source, store_instance_id, session_id, attention_seq, run_epoch, outcome, payload, status, attempt_count, "
            "next_attempt_at, expires_at, created_at, updated_at) "
            "VALUES(?, ?, ?, ?, ?, ?, '/ui', ?, ?, ?, 1, 'completed', '', 'pending', 0, "
            "datetime('now', '-5 seconds'), ?, datetime('now'), datetime('now'))",
            (event_id, turn_id, resp_id, sub_id, win_id, doc_id, store_id, session_id, seq, now_ms + 300_000),
        )
        conn.commit()
    finally:
        conn.close()


def wait_for(predicate, timeout=8.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.1)
    return predicate()


def main():
    binary = sys.argv[1]
    token = "push-deliver-secret"
    auth = {"Authorization": f"Bearer {token}"}
    jauth = {**auth, "Content-Type": "application/json"}

    _, vapid_priv_bytes, vapid_pub_bytes = gen_p256_pair()
    ua_priv, _, ua_pub_bytes = gen_p256_pair()
    auth_secret = b"\x01\x02\x03\x04\x05\x06\x07\x08\x09\x0a\x0b\x0c\x0d\x0e\x0f\x10"

    vapid_pub_b64 = b64u_enc(vapid_pub_bytes)
    vapid_priv_b64 = b64u_enc(vapid_priv_bytes)
    ua_pub_b64 = b64u_enc(ua_pub_bytes)
    auth_b64 = b64u_enc(auth_secret)

    with FakePushServer() as push_srv:
        push_base = f"http://127.0.0.1:{push_srv.server_address[1]}"
        push_srv.status_by_path["/push/ok"] = 201
        push_srv.status_by_path["/push/gone"] = 410

        w = Web(binary, "--token", token, auth=True)
        w.env["XDG_DATA_HOME"] = str(w.home / ".local" / "share")
        cfg_path = Path(w.env["TERM_LLM_CONFIG"])
        cfg_path.write_text(
            cfg_path.read_text()
            + "\nserve:\n  web_push:\n"
            + f"    vapid_public_key: {vapid_pub_b64}\n"
            + f"    vapid_private_key: {vapid_priv_b64}\n"
            + "    subject: mailto:test@example.com\n"
        )
        with w:
            db_path = Path(w.env["XDG_DATA_HOME"]) / "term-llm" / "sessions.db"
            # Read or initialize store_instance_id via /v1/attention.
            st, _, att_body = w.get("/ui/v1/attention?kind=unseen", headers=auth)
            assert st == 200, (st, att_body)
            store_id = json.loads(att_body)["store_instance_id"]

            # Subscribe two endpoints: /push/ok (201) and /push/gone (410).
            st, _, body = w.request(
                "POST",
                "/ui/v1/push/subscribe",
                json.dumps({"endpoint": f"{push_base}/push/ok", "keys": {"p256dh": ua_pub_b64, "auth": auth_b64}}).encode(),
                jauth,
            )
            assert st == 201, (st, body)
            sub_ok = json.loads(body)["id"]

            st, _, body = w.request(
                "POST",
                "/ui/v1/push/subscribe",
                json.dumps({"endpoint": f"{push_base}/push/gone", "keys": {"p256dh": ua_pub_b64, "auth": auth_b64}}).encode(),
                jauth,
            )
            assert st == 201, (st, body)
            sub_gone = json.loads(body)["id"]

            # Case A: Active presence suppresses push delivery.
            pres = {
                "version": 2,
                "source": "/ui",
                "window_id": "win-delivery-1",
                "document_id": "doc-delivery-1",
                "subscription_id": sub_ok,
                "sequence": 1,
                "active": True,
                "expires_at": future_iso(30),
            }
            assert w.request("POST", "/ui/v1/push/presence", json.dumps(pres).encode(), jauth)[0] == 200

            seed_outbox_item(
                db_path, store_id, "sess-push-ok", 50, "Deploy check",
                "evt-push-ok-1", "turn-push-ok-1", "resp-push-ok-1",
                sub_ok, "win-delivery-1", "doc-delivery-1", 10,
            )
            time.sleep(2.5)
            with push_srv.lock:
                assert len(push_srv.received) == 0, f"active window should suppress push: {push_srv.received}"

            # Case B: Window goes inactive -> encrypted VAPID push delivered and decrypted!
            pres_off = {**pres, "sequence": 2, "active": False, "expires_at": future_iso(30)}
            assert w.request("POST", "/ui/v1/push/presence", json.dumps(pres_off).encode(), jauth)[0] == 200

            assert wait_for(lambda: len(push_srv.received) >= 1, timeout=8.0), "push was not delivered after window went inactive"
            with push_srv.lock:
                req = push_srv.received[0]
            assert req["path"] == "/push/ok", req
            hdrs = req["headers"]
            assert hdrs.get("content-encoding") == "aes128gcm", hdrs
            assert int(hdrs.get("ttl", "0")) > 0, hdrs
            want_topic = b64u_enc(hashlib.sha256(b"evt-push-ok-1").digest())[:32]
            assert hdrs.get("topic") == want_topic, (hdrs.get("topic"), want_topic)

            verify_vapid_header(hdrs["authorization"], vapid_pub_bytes, push_base)
            decrypted = json.loads(decrypt_aes128gcm(req["body"], ua_priv, ua_pub_bytes, auth_secret))
            assert decrypted["version"] == 2 and decrypted["kind"] == "completion", decrypted
            assert decrypted["event_id"] == "evt-push-ok-1", decrypted
            assert decrypted["session_id"] == "sess-push-ok" and decrypted["attention_seq"] == 10, decrypted
            assert decrypted["title"] == "Deploy check" and decrypted["body"] == "Response ready", decrypted
            assert decrypted["url"] == "/ui/chat/sess-push-ok", decrypted

            def outbox_status(event_id):
                c = sqlite3.connect(str(db_path))
                try:
                    row = c.execute("SELECT status FROM completion_push_outbox WHERE event_id=?", (event_id,)).fetchone()
                    return row[0] if row else None
                finally:
                    c.close()

            assert wait_for(lambda: outbox_status("evt-push-ok-1") == "delivered", timeout=5.0), outbox_status("evt-push-ok-1")

            # Case C: 410 Gone marks subscription stale and outbox item dead.
            seed_outbox_item(
                db_path, store_id, "sess-push-gone", 51, "Stale sub",
                "evt-push-gone-1", "turn-push-gone-1", "resp-push-gone-1",
                sub_gone, "win-delivery-2", "doc-delivery-2", 11,
            )
            assert wait_for(lambda: outbox_status("evt-push-gone-1") == "dead", timeout=8.0), outbox_status("evt-push-gone-1")
            c = sqlite3.connect(str(db_path))
            try:
                sub_row = c.execute("SELECT status, last_failure_code FROM push_subscriptions WHERE id=?", (sub_gone,)).fetchone()
                assert sub_row == ("stale", "http_410"), sub_row
            finally:
                c.close()


if __name__ == "__main__":
    main()
