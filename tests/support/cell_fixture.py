"""Provider-facing Code Mode receipts and model-directed follow-up turns."""

import json


def cell_receipt(content):
    # Pinned Go internal/codemode/tool/exec.go appends the compact JSON
    # envelope after the emitted text (which may itself contain newlines/JSON).
    output, separator, metadata = content.rpartition("\n")
    assert separator, content
    receipt = json.loads(metadata)
    assert "output" not in receipt, receipt
    return dict(receipt, output=output)


class CellTurns(list):
    """Resolve follow-up cell IDs from the earlier result on the model wire."""

    def __getitem__(self, index):
        turn = super().__getitem__(index)
        if not isinstance(turn, dict):
            return turn
        calls = []
        for call_id, name, args in turn["calls"]:
            if "cell_from" in args:
                args = dict(args)
                source = args.pop("cell_from")
                messages = self.run.requests[index]["messages"]
                content, = (m["content"] for m in messages
                            if m.get("tool_call_id") == source and m["role"] == "tool")
                args["cell_id"] = cell_receipt(content)["cell_id"]
            calls.append((call_id, name, args))
        return dict(turn, calls=calls)
