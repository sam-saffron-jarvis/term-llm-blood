"""Offline native ACP: --tools none rejects a shell request and still finishes."""

from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory


MODEL = "gemini-4-neon-high"
PEER = (Path(__file__).resolve().parents[1] / 'support' / 'acp_peer.py').resolve()
TURN = ["initialize", "session/new", "session/set_config_option", "session/prompt"]


def check(source, mode):
    with TemporaryDirectory(prefix=f"blood-a35-{mode}-") as temp:
        root = Path(temp)
        bin_dir = root / "bin"
        home = root / "home"
        bin_dir.mkdir(mode=0o700)
        home.mkdir(mode=0o700)
        exe = bin_dir / "term-llm"
        peer = bin_dir / "agy"
        # Copy only the CLI, not any SDK or helper installed alongside it.
        for original, target in ((source, exe), (PEER, peer)):
            shutil.copyfile(original, target)
            target.chmod(0o700)
        peer.with_name("mode").write_text(mode + "\n", encoding="utf-8")
        config = root / "config.yaml"
        config.write_text(f"default_provider: agy-bin\nproviders:\n"
                          f"  agy-bin: {{model: {MODEL}}}\n", encoding="utf-8")
        config.chmod(0o600)
        env = dict(HOME=str(home), PATH=str(bin_dir), TMPDIR=str(root),
                   XDG_CONFIG_HOME=str(home / "config"), XDG_DATA_HOME=str(home / "data"),
                   XDG_CACHE_HOME=str(home / "cache"), XDG_STATE_HOME=str(home / "state"),
                   TERM="dumb", LC_ALL="C.UTF-8", NO_COLOR="1", TERM_LLM_SKIP_UPDATE_CHECK="1")
        env.update(dict.fromkeys(("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                                  "http_proxy", "https_proxy", "all_proxy"), "http://127.0.0.1:1"))
        result = subprocess.run(
            [str(exe), "--config", str(config), "--no-session", "ask", "--text",
             "--no-spinner", "--no-search", "--no-web-fetch", "--tools", "none",
             "-p", f"agy-bin:{MODEL}", "Finish the synthetic turn."],
            cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=20,
        )
        events_path = peer.with_name("events")
        events = events_path.read_text(encoding="utf-8").splitlines() if events_path.exists() else []
        assert not peer.with_name("count.txt").exists(), f"{mode}: shell command executed"
        assert events[:len(TURN)] == TURN, f"{mode}: missing or out-of-order ACP methods"
        assert all(method in ("session/cancel", "session/close") for method in events[len(TURN):]), (
            f"{mode}: unexpected ACP method or retry after the prompt"
        )
        # The deny peer sends this answer only after validating the matching reject_once reply.
        assert result.returncode == 0, f"{mode}: ask exited with status {result.returncode}"
        assert result.stdout.strip() == b"FINISHED", f"{mode}: missing clean ACP completion"


if __name__ == "__main__":
    binary = Path(sys.argv[1])
    assert binary.is_absolute(), "pass the absolute path to the term-llm binary"
    for case in ("ok", "deny"):
        check(binary, case)
    print("OK: direct ACP rejects shell permission with tools disabled and completes")
