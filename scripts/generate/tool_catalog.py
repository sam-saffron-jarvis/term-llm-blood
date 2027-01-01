#!/usr/bin/env python3
"""Regenerate the standalone tool catalog from measured Go OpenAI schemas.

Usage: python3 scripts/generate/tool_catalog.py tests/testdata/tool_schemas/all.json \
           tests/testdata/tool_schemas/inspect_media.json > src/internal/tools/catalog.inc
Inputs are arrays of OpenAI function definitions, not conversation logs.
"""

import argparse
import json
from pathlib import Path


DESCRIPTIONS = {
    "ask_user": "Ask the user focused multiple-choice questions in the terminal.",
    "cancel_agent": "Cancel a standalone child from this chat.",
    "continue_agent": "With approval, resume a stopped standalone child from this chat; no live steering.",
    "edit_file": "With approval, replace uniquely matched text in a scoped file.",
    "glob": "Find files by glob, including recursive **, under an allowed directory (default cwd).",
    "grep": "Search scoped files by regex with optional context and file filters (default cwd).",
    "image_generate": "Request approval to generate an image from a prompt or scoped input images.",
    "initiate_handover": "With approval, switch this chat to a local agent profile by name.",
    "inspect_media": "Inspect scoped local audio/video metadata or sample a short explicit interval; no URLs.",
    "list_agents": "List standalone children from this chat only.",
    "manage_workspace": "List or revoke chat-scoped roots; granting access outside cwd requires approval.",
    "queue_agent": "With approval, start a local standalone child in the background. No model override or persisted jobs.",
    "read_file": "Read numbered lines from a scoped regular file.",
    "run_agent_script": "With approval, run a named script installed with the current agent profile.",
    "shell": "With approval, run the exact shell command. The starting directory must be in scope (default cwd); this is not a sandbox.",
    "show_media": "Show an existing scoped local media or text file in this chat.",
    "spawn_agent": "With approval, start a local standalone child in a scoped directory. No model override.",
    "unified_diff": "With approval, apply a unified diff to scoped files.",
    "view_image": "Attach a scoped local image for inspection.",
    "wait_agent": "Collect or peek at this chat's standalone children; durable watches are unsupported.",
    "wait_for_jobs": "Collect background children from this chat by returned IDs; no persisted jobs.",
    "write_file": "With approval, create or overwrite a scoped file with the supplied content.",
}

# Keep only argument notes that add information not obvious from the shape.
ARG_NOTES = {
    "ask_user": {"questions.items.header": "Short title, at most 12 characters."},
    "continue_agent": {"force": "Not supported; omit."},
    "edit_file": {"old_text": "Unique old text; <<<elided>>> can match intervening text."},
    "grep": {"include": "Include glob.", "exclude": "Exclude glob.", "type": "Ripgrep file type."},
    "initiate_handover": {"agent": "Local profile name, not a path."},
    "inspect_media": {
        "mode": "Use metadata first; read requires start_ms and end_ms.",
        "start_ms": "Inclusive start for read.",
        "end_ms": "Exclusive end for read; interval at most 12000 ms.",
        "fps": "Frames per second; zero skips video.",
    },
    "manage_workspace": {"reason": "Required for grant.", "grant_id": "ID of an additional grant to revoke."},
    "queue_agent": {"agent_name": "Local profile name, not a path.", "model": "Not supported; omit.",
                    "notify_when_done": "Cross-session notification is unsupported; omit."},
    "read_file": {"start_line": "1-indexed start; default 1.", "end_line": "Inclusive end; default EOF."},
    "run_agent_script": {"script": "Installed filename only, not a path."},
    "spawn_agent": {"agent_name": "Local profile name, not a path.", "model": "Not supported; omit.",
                    "notify_when_done": "Cross-session notification is unsupported; omit.", "wait": "Seconds to wait; zero detaches."},
    "view_image": {"prompt": "Alias for question."},
    "wait_agent": {"mode": "Use collect or peek; watch is unsupported.", "max_wait": "Seconds to wait; zero polls."},
    "wait_for_jobs": {"run_ids": "IDs returned by queue_agent; preferred over job_ids."},
}


def compact_schema(schema, notes, path=""):
    """Preserve Go's validation constraints while replacing verbose prose."""
    out = {key: value for key, value in schema.items() if key != "description"}
    if "properties" in out:
        out["properties"] = {
            name: compact_schema(prop, notes, f"{path}.{name}" if path else name)
            for name, prop in out["properties"].items()
        }
    for key in ("items", "additionalProperties"):
        if isinstance(out.get(key), dict):
            out[key] = compact_schema(out[key], notes, f"{path}.{key}")
    if path in notes:
        out["description"] = notes[path]
    return out


def build_catalog(default, opt_in):
    catalog = {}
    for entry in [*default, *opt_in]:
        if entry["type"] != "function":
            raise ValueError("expected an OpenAI function definition")
        function = entry["function"]
        name = function["name"]
        parameters = compact_schema(function["parameters"], ARG_NOTES.get(name, {}))
        output = {"type": "function", "function": {
            "name": name, "description": DESCRIPTIONS[name], "parameters": parameters,
        }}
        if name in catalog and catalog[name] != output:
            raise ValueError(f"conflicting measured schemas for {name}")
        catalog[name] = output
    if catalog.keys() != DESCRIPTIONS.keys():
        raise ValueError(f"missing measured schemas: {sorted(DESCRIPTIONS.keys() - catalog.keys())}")
    return [catalog[name] for name in sorted(catalog)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("all", type=Path)
    parser.add_argument("inspect_media", type=Path)
    args = parser.parse_args()
    entries = build_catalog(*(json.loads(path.read_text(encoding="utf-8"))
                              for path in (args.all, args.inspect_media)))
    print("/* Generated by scripts/generate/tool_catalog.py; do not edit. */")
    print('static const char lt_catalog_json[] =\n    "["')
    for i, entry in enumerate(entries):
        packed = json.dumps(entry, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
        # A second quoting pass escapes the JSON for the C string literal.
        print("    " + json.dumps(("," if i else "") + packed).replace("?", r"\?"))
    print('    "]";')


if __name__ == "__main__":
    main()
