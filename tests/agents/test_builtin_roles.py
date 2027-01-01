#!/usr/bin/env python3
"""Built-in role metadata and PTY tool ceilings against a loopback fixture.

Run with: python3 -B tests/agents/test_builtin_roles.py /absolute/path/to/term-llm
"""

from pathlib import Path
import subprocess
import sys
import tempfile

from chat_driver import Chat


READ = {"read_file", "glob", "grep"}
EDIT = READ | {"write_file", "edit_file"}
REVIEW = READ | {"shell"}
WORKSPACE = {"manage_workspace"}
WEB = {"read_url", "web_search"}
DEVELOPER_DEFAULT = EDIT | {"shell", "ask_user"}
DEVELOPER_ENABLED = DEVELOPER_DEFAULT | {
    "view_image", "inspect_media", "show_media", "image_generate",
    "spawn_script", "wait_script", "cancel_script",
    "spawn_agent", "wait_agent", "continue_agent", "cancel_agent", "list_agents",
    "update_plan", "session_search", "session_read",
}

# Values from the pinned Go role manifests, including developer/agent.yaml's
# planning, recall and script/agent tool entries and their lifecycle companions.
PROFILES = {
    "codebase": ("Answer questions about source code repositories", 200,
                 REVIEW | {"view_image", "show_media"}),
    "developer": ("Implement code changes, fixes, and features", 2000, DEVELOPER_ENABLED),
    "editor": ("File editing assistant", 200, EDIT),
    "reviewer": ("Code review assistant (read-only)", 200, REVIEW),
}


def check_show(binary):
    with tempfile.TemporaryDirectory(prefix="roles-") as directory:
        root = Path(directory)
        env = {
            "HOME": str(root), "LC_ALL": "C.UTF-8", "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            **{f"XDG_{kind}_HOME": str(root / kind.lower())
               for kind in ("CACHE", "CONFIG", "DATA", "STATE")},
        }
        for role, (description, turns, tools) in PROFILES.items():
            result = subprocess.run([binary, "agents", "show", role], cwd=root, env=env,
                                    capture_output=True, text=True, timeout=3)
            assert result.returncode == 0, (role, result.returncode, result.stderr)
            header = result.stdout.partition("\nSystem prompt:")[0]
            lines = {line.strip() for line in header.splitlines()}
            expected = {f"Agent: {role}", "Source: builtin", f"Description: {description}",
                        f"Max turns: {turns}"}
            assert expected <= lines, (role, expected - lines, result.stdout)
            label = "Tools (enabled):"
            tool_lines = [line[len(label):] for line in lines if line.startswith(label)]
            assert len(tool_lines) == 1, (role, result.stdout)
            names = [name.strip() for name in tool_lines[0].split(",")]
            assert set(names) == tools and len(names) == len(tools), (role, names, tools)


def check_chat(role, expected, *flags):
    reply = "Role fixture completed."
    with Chat(args=("-p", "ollama:fixture", *flags, f"@{role}"), turns=[[reply]],
              start=.02, gap=.01) as chat:
        chat.send("Please reply with a short acknowledgement.\r")
        chat.expect(reply, timeout=4)
        assert chat.quit() == 0, (role, chat.text[-900:])
        assert len(chat.requests) == 1, (role, chat.requests)
        names = [entry["function"]["name"] for entry in chat.requests[0].get("tools", [])]
        assert set(names) == expected and len(names) == len(expected), (role, flags, names, expected)


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    check_show(Path(sys.argv[1]).resolve(strict=True))

    # Use the same overbroad selection for each role. Reviewer cannot edit,
    # editor cannot shell, and even developer cannot get unrelated tools.
    selection = "read_file,glob,grep,write_file,edit_file,shell,ask_user,unified_diff"
    # Go automatically derives workspace access management from path tools
    # and independently enables search for editor and developer. Retain the
    # stricter native chat role ceilings on explicitly selected file tools.
    for role, expected in (("reviewer", REVIEW), ("editor", EDIT | WEB),
                           ("developer", DEVELOPER_DEFAULT | WEB)):
        check_chat(role, expected | WORKSPACE, "--tools", selection)
    # Session recall is separately scoped; this fixture has no eligible history.
    check_chat("developer", DEVELOPER_ENABLED - {"session_search", "session_read"} | WORKSPACE | WEB)
    print("OK: built-in role metadata and PTY tool ceilings")


if __name__ == "__main__":
    main()
