#!/usr/bin/env python3
"""POST /v1/transcribe: auth, multipart validation, binary audio round-trip, Safari MIME override, silence shortcut, and api/web support."""

from email.parser import BytesParser
from email.policy import default
import http.server
import io
import json
import math
from pathlib import Path
import struct
import sys
import threading
import wave

from web_fixture import Web


def make_wav(amplitude: int, frames: int = 1600, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        samples = [
            int(amplitude * math.sin(2.0 * math.pi * 440.0 * i / rate))
            for i in range(frames)
        ]
        wf.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return buf.getvalue()


def encode_multipart(boundary: str, parts: list[tuple[str, str | None, str | None, bytes]]) -> tuple[bytes, str]:
    out = bytearray()
    for name, filename, ctype, data in parts:
        out.extend(f"--{boundary}\r\n".encode("ascii"))
        disp = f'form-data; name="{name}"'
        if filename is not None:
            disp += f'; filename="{filename}"'
        out.extend(f"Content-Disposition: {disp}\r\n".encode("utf-8"))
        if ctype is not None:
            out.extend(f"Content-Type: {ctype}\r\n".encode("utf-8"))
        out.extend(b"\r\n")
        out.extend(data)
        out.extend(b"\r\n")
    out.extend(f"--{boundary}--\r\n".encode("ascii"))
    return bytes(out), f"multipart/form-data; boundary={boundary}"


class FakeWhisperServer(http.server.HTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), FakeWhisperHandler)
        self.calls = []
        self.next_text = "  hello from audio  "
        self.thread = threading.Thread(target=self.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.shutdown()
        self.server_close()
        self.thread.join(timeout=2)


class FakeWhisperHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def _read_body(self) -> bytes:
        if "chunked" in self.headers.get("Transfer-Encoding", "").lower():
            out = bytearray()
            while True:
                line = self.rfile.readline().strip()
                if not line:
                    break
                sz = int(line.split(b";", 1)[0], 16)
                if sz == 0:
                    self.rfile.readline()
                    break
                out.extend(self.rfile.read(sz))
                self.rfile.read(2)
            return bytes(out)
        length = int(self.headers.get("Content-Length", "0"))
        return self.rfile.read(length)

    def do_POST(self):
        raw = self._read_body()
        ctype = self.headers.get("Content-Type", "")
        msg = BytesParser(policy=default).parsebytes(
            f"Content-Type: {ctype}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8") + raw
        )
        fields = {}
        file_info = {}
        for part in msg.iter_parts():
            name = part.get_param("name", header="content-disposition")
            fname = part.get_filename()
            payload = part.get_payload(decode=True) or b""
            if name == "file":
                file_info = {"filename": fname, "bytes": payload}
            elif name:
                fields[name] = payload.decode("utf-8", errors="replace")
        self.server.calls.append({
            "path": self.path,
            "auth": self.headers.get("Authorization", ""),
            "fields": fields,
            "file": file_info,
        })
        resp = json.dumps({"text": self.server.next_text}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(resp)))
        self.end_headers()
        self.wfile.write(resp)


def main():
    binary = sys.argv[1]
    token = "transcribe-secret"
    auth = {"Authorization": f"Bearer {token}"}
    speech_wav = make_wav(amplitude=8000, frames=16000)
    silent_wav = make_wav(amplitude=0, frames=16000)
    assert b"\x00" in speech_wav, "speech WAV must contain NUL bytes to verify binary transport"

    with FakeWhisperServer() as whisper:
        base_url = f"http://127.0.0.1:{whisper.server_address[1]}/v1"
        extra_cfg = (
            "\ntranscription:\n"
            "  provider: whisperbox\n"
            "  model: whisper-1\n"
            "providers:\n"
            "  ollama:\n"
            "    type: openai_compatible\n"
            "    model: tiny\n"
            "    base_url: http://127.0.0.1:1/v1\n"
            "    api_key: demo\n"
            "  whisperbox:\n"
            "    type: openai_compatible\n"
            f"    base_url: {base_url}\n"
            "    api_key: upstream-key\n"
        )

        # 1. serve web with bearer auth
        w = Web(binary, "--token", token, auth=True)
        cfg_path = Path(w.env["TERM_LLM_CONFIG"])
        cfg_path.write_text("default_provider: ollama\n" + extra_cfg)
        with w:
            body, ctype = encode_multipart("b1", [("file", "note.wav", "audio/wav", speech_wav)])

            # Unauthorized denied without hitting upstream.
            st, _, _ = w.request("POST", "/ui/v1/transcribe", body, {"Content-Type": ctype})
            assert st == 401 and len(whisper.calls) == 0, (st, len(whisper.calls))
            st, _, _ = w.request("POST", "/ui/v1/transcribe", body, {"Authorization": "Bearer wrong", "Content-Type": ctype})
            assert st == 401 and len(whisper.calls) == 0, (st, len(whisper.calls))

            # Non-POST returns 405 with Allow: POST.
            st, hdrs, _ = w.get("/ui/v1/transcribe", headers=auth)
            assert st == 405 and hdrs.get("allow") == "POST" and len(whisper.calls) == 0, (st, hdrs)

            # Non-multipart body returns 400.
            st, _, _ = w.request("POST", "/ui/v1/transcribe", b"{}", {**auth, "Content-Type": "application/json"})
            assert st == 400 and len(whisper.calls) == 0, st

            # Missing file part returns 400.
            no_file, no_file_ct = encode_multipart("b2", [("language", None, None, b"en")])
            st, _, resp_b = w.request("POST", "/ui/v1/transcribe", no_file, {**auth, "Content-Type": no_file_ct})
            assert st == 400 and b"file is required" in resp_b and len(whisper.calls) == 0, (st, resp_b)

            # Unsupported file extension returns 400 with "unsupported".
            bad_ext, bad_ext_ct = encode_multipart("b3", [("file", "voice-note.bin", "application/octet-stream", b"nope")])
            st, _, resp_b = w.request("POST", "/ui/v1/transcribe", bad_ext, {**auth, "Content-Type": bad_ext_ct})
            assert st == 400 and b"unsupported" in resp_b.lower() and len(whisper.calls) == 0, (st, resp_b)

            # Empty audio returns 400.
            empty_body, empty_ct = encode_multipart("b4", [("file", "empty.wav", "audio/wav", b"")])
            st, _, resp_b = w.request("POST", "/ui/v1/transcribe", empty_body, {**auth, "Content-Type": empty_ct})
            assert st == 400 and b"empty" in resp_b.lower() and len(whisper.calls) == 0, (st, resp_b)

            # Pure silence valid WAV shortcuts to {"text": ""} without hitting upstream.
            sil_body, sil_ct = encode_multipart("b5", [("file", "quiet.wav", "audio/wav", silent_wav)])
            st, _, resp_b = w.request("POST", "/ui/v1/transcribe", sil_body, {**auth, "Content-Type": sil_ct})
            assert st == 200 and json.loads(resp_b) == {"text": ""} and len(whisper.calls) == 0, (st, resp_b, len(whisper.calls))

            # Binary WAV with language succeeds and forwards exact bytes & auth to upstream.
            ok_body, ok_ct = encode_multipart(
                "b6",
                [
                    ("file", "speech.wav", "audio/wav", speech_wav),
                    ("language", None, None, b"en"),
                ],
            )
            st, _, resp_b = w.request("POST", "/ui/v1/transcribe", ok_body, {**auth, "Content-Type": ok_ct})
            assert st == 200 and json.loads(resp_b) == {"text": "hello from audio"}, (st, resp_b)
            assert len(whisper.calls) == 1
            call = whisper.calls[0]
            assert call["path"] == "/v1/audio/transcriptions", call
            assert call["auth"] == "Bearer upstream-key", call
            assert call["fields"].get("model") == "whisper-1", call
            assert call["fields"].get("language") == "en", call
            assert call["file"]["bytes"] == speech_wav, "binary WAV bytes corrupted"
            assert call["file"]["filename"].endswith(".wav"), call["file"]["filename"]

            # Safari MP4 mislabeled as recording.webm normalizes to .m4a.
            whisper.next_text = "safari clip"
            safari_bytes = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
            saf_body, saf_ct = encode_multipart(
                "b7",
                [("file", "recording.webm", "audio/mp4; codecs=mp4a", safari_bytes)],
            )
            st, _, resp_b = w.request("POST", "/ui/v1/transcribe", saf_body, {**auth, "Content-Type": saf_ct})
            assert st == 200 and json.loads(resp_b) == {"text": "safari clip"}, (st, resp_b)
            assert len(whisper.calls) == 2
            assert whisper.calls[1]["file"]["filename"].endswith(".m4a"), whisper.calls[1]["file"]["filename"]
            assert whisper.calls[1]["file"]["bytes"] == safari_bytes

        # 2. serve api (no web UI) also serves /v1/transcribe
        w_api = Web(binary, "--token", token, auth=True)
        w_api.args = ["serve", "api", "--token", token]
        cfg_path = Path(w_api.env["TERM_LLM_CONFIG"])
        cfg_path.write_text("default_provider: ollama\n" + extra_cfg)
        with w_api:
            whisper.next_text = "api mode ok"
            api_body, api_ct = encode_multipart("b8", [("file", "note.wav", "audio/wav", speech_wav)])
            st, _, resp_b = w_api.request("POST", "/ui/v1/transcribe", api_body, {**auth, "Content-Type": api_ct})
            assert st == 200 and json.loads(resp_b) == {"text": "api mode ok"}, (st, resp_b)


if __name__ == "__main__":
    main()
