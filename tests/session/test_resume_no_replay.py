#!/usr/bin/env python3
"""An approved write executes only in its original turn, not after resume."""

import json
import subprocess

from chatgpt_driver import GPT
from test_resume_browser import assert_dialogue, chat_for
from test_resume_chat_start import show_detail


def main():
    question, answer = "Original approved write question", "Original visible answer"
    prompt, reply = "After restart question", "After restart answer"
    filename, content, call_id = "side-effect-canary.txt", "Synthetic write content\n", "call_resume_canary"
    system = "Current launch system"
    item = {"type": "function_call", "id": "fc_resume_canary", "call_id": call_id,
            "name": "write_file", "status": "completed",
            "arguments": json.dumps({"path": filename, "content": content})}
    events = [
        {"type": "response.output_item.added", "output_index": 0,
         "item": {**item, "status": "in_progress", "arguments": ""}},
        {"type": "response.function_call_arguments.delta", "output_index": 0,
         "item_id": item["id"], "delta": item["arguments"]},
        {"type": "response.output_item.done", "output_index": 0, "item": item},
        {"type": "response.completed", "response": {
            "id": "resp_resume_canary", "status": "completed", "output": [item]}},
    ]
    with GPT() as gpt:
        db = gpt.root / "no-replay.db"
        gpt.turns = [events, answer, reply]
        with chat_for(gpt, db, "--approval", "prompt", "--tools", "write_file", "-m", "Prior system") as chat:
            target = chat.root / filename
            chat.send(question + "\r")
            chat.expect("Allow write_file?")
            chat.expect("y/n")
            assert not target.exists() and len(gpt.requests) == 1
            chat.send("y")
            chat.expect(answer)
            chat.expect_idle()
            assert target.read_bytes() == content.encode()
            assert len(gpt.requests) == 2
            call, receipt = gpt.requests[1]["input"][-2:]
            assert call["type"] == "function_call" and call["name"] == "write_file"
            assert call["call_id"] == receipt["call_id"] == call_id
            assert receipt["type"] == "function_call_output"
            assert receipt["output"] == f"Created new file: {target.resolve()} (1 lines).", receipt
            before = show_detail(gpt, db, "#1")
            assert [(m["role"], m["text_content"]) for m in before["messages"]] == [
                ("user", question), ("tool", "write_file"), ("assistant", answer)]
            assert chat.quit() == 0

            # Restart in the original cwd, after removing the approved output.
            # The new launch has no tools enabled and uses its own system text.
            target.unlink()
            session_id = before["session"]["id"]
            result = subprocess.run([gpt.binary, "ask", "--session-db", str(db),
                                     "--resume=" + session_id, "-m", system, prompt],
                                    cwd=chat.root, env=gpt.env, input=b"",
                                    capture_output=True, timeout=10)
            assert result.returncode == 0 and result.stderr == b"", result.stderr
            assert result.stdout == (reply + "\n\n").encode(), result.stdout
            assert not target.exists()
        assert len(gpt.requests) == 3
        resumed = gpt.requests[-1]
        assert_dialogue(resumed, [("developer", system), ("user", question),
                        ("assistant", answer), ("user", prompt)])
        assert not resumed.get("tools"), resumed
        wire = json.dumps(resumed)
        for excluded in (filename, content.strip(), call_id, "write_file", "Created new file:", "Prior system"):
            assert excluded not in wire, (excluded, wire)
        assert not (gpt.root / filename).exists()
        after = show_detail(gpt, db, session_id)
        assert after["messages"][:-2] == before["messages"]
        assert after["session"]["user_turns"] == 2
        assert len(gpt.requests) == 3
    print("OK: confirmed write occurred after approval; restart sent only visible dialogue and did not write")


if __name__ == "__main__":
    main()
