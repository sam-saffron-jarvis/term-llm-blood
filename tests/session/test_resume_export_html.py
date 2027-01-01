#!/usr/bin/env python3
"""Offline HTML session export escaping and inertness.

Run with: python3 -B tests/session/test_resume_export_html.py ./term-llm [unittest options].
"""

from __future__ import annotations

import json
import sys
import unittest
from html.parser import HTMLParser

from chatgpt_driver import GPT


USER_CANARY = (
    'VISIBLE_USER_MARKUP_CANARY_26 '
    '<fake-markup data-canary="user-markup-26">markup</fake-markup> '
    '<script>user_script_canary_26()</script> '
    '<img src="//user-image-resource-canary.invalid/pixel.png" '
    'onerror="user_image_handler_canary_26()"> '
    '<link rel="stylesheet" href="//user-style-resource-canary.invalid/theme.css"> '
    '<iframe src="javascript:user_frame_handler_canary_26()"></iframe> '
    '&lt;entity-user-canary-26&gt; &amp; '
    '& "double-quote-user-canary-26" \'single-quote-user-canary-26\' '
    'GT_USER_ESCAPE_CANARY_26> AMP_USER_CANARY_26 </pre>'
)

ASSISTANT_VISIBLE_CANARY = (
    "VISIBLE_ASSISTANT_MARKUP_CANARY_26\n"
    "Original **Markdown** and `inline code` stay literal.\n"
    "<style>@import //assistant-style-resource-canary.invalid/a.css; "
    ".x{background-image:url(//assistant-style-resource-canary.invalid/bg.png)}</style>\n"
    '<script src="//assistant-script-resource-canary.invalid/active.js">'
    "assistant_script_canary_26()</script>\n"
    '<svg onload="assistant_svg_handler_canary_26()">'
    '<image href="//assistant-svg-resource-canary.invalid/image.png"></image></svg>\n'
    '<meta http-equiv="refresh" '
    'content="0;url=//assistant-refresh-resource-canary.invalid/page">\n'
    '<object data="//assistant-object-resource-canary.invalid/x"></object>\n'
    '<embed src="//assistant-embed-resource-canary.invalid/y">\n'
    '<form action="//assistant-form-resource-canary.invalid/post">'
    '<button formaction="javascript:assistant_button_canary_26()">go</button></form>\n'
    "&lt;entity-assistant-canary-26&gt; &amp; "
    '& "double-quote-assistant-canary-26"\n'
    "VISIBLE_ASSISTANT_END_26"
)

CONTROL_RAW = (
    "CONTROL_BEFORE_26"
    "\x1b[31mCSI_CONTROL_SURVIVOR_CANARY_26\x1b[0m"
    "\x07"
    "\x1b]0;OSC_CONTROL_DROPPED_CANARY_26\x07"
    "\u202eBIDI_CONTROL_SURVIVOR_CANARY_26\u202c"
    "CONTROL_AFTER_26"
)

CONTROL_EXPECTED = (
    "CONTROL_BEFORE_26"
    "CSI_CONTROL_SURVIVOR_CANARY_26"
    "BIDI_CONTROL_SURVIVOR_CANARY_26"
    "CONTROL_AFTER_26"
)

ASSISTANT_REPLY = (
    ASSISTANT_VISIBLE_CANARY + "\n" + CONTROL_RAW + "\nASSISTANT_FINAL_TAIL_26"
)
ASSISTANT_EXPECTED = (
    ASSISTANT_VISIBLE_CANARY + "\n" + CONTROL_EXPECTED + "\nASSISTANT_FINAL_TAIL_26"
)

SYSTEM_CANARY = "HIDDEN_SYSTEM_PROVIDER_CANARY_26"
REASONING_SUMMARY_CANARY = "HIDDEN_REASONING_SUMMARY_PROVIDER_CANARY_26"
REASONING_OPAQUE_CANARY = "HIDDEN_REASONING_OPAQUE_PROVIDER_CANARY_26"

ACTIVE_OR_RESOURCE_TAGS = {
    "applet",
    "audio",
    "base",
    "button",
    "canvas",
    "embed",
    "form",
    "frame",
    "frameset",
    "iframe",
    "img",
    "input",
    "link",
    "math",
    "noscript",
    "object",
    "option",
    "portal",
    "script",
    "select",
    "source",
    "svg",
    "template",
    "textarea",
    "track",
    "video",
}

RESOURCE_ATTRIBUTES = {
    "action",
    "archive",
    "background",
    "cite",
    "codebase",
    "data",
    "formaction",
    "formtarget",
    "ismap",
    "longdesc",
    "manifest",
    "ping",
    "poster",
    "profile",
    "src",
    "srcset",
    "target",
    "usemap",
    "xlink:href",
}

UNSAFE_CONTROL_CODEPOINTS = {
    0x061C,
    0x200E,
    0x200F,
    *range(0x202A, 0x202F),
    *range(0x2066, 0x2070),
}


class HTMLAudit(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags = []
        self.elements = []
        self.pre_text = []
        self.style_text = []
        self._pre_depth = 0
        self._style_depth = 0

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        normalized = [(name.lower(), value or "") for name, value in attrs]
        self.tags.append(tag)
        self.elements.append((tag, normalized))
        if tag == "pre":
            self._pre_depth += 1
        elif tag == "style":
            self._style_depth += 1

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag == "pre" and self._pre_depth:
            self._pre_depth -= 1
        elif tag == "style" and self._style_depth:
            self._style_depth -= 1

    def handle_data(self, data):
        if self._pre_depth:
            self.pre_text.append(data)
        if self._style_depth:
            self.style_text.append(data)


class HTMLExportCanaries(unittest.TestCase):
    maxDiff = None

    def provider_traffic(self, fixture):
        return fixture.gets, len(fixture.requests), len(fixture.headers)

    def assert_no_controls(self, text, label):
        for character in ("\x00", "\x07", "\x1b", "\x7f"):
            self.assertNotIn(character, text, f"{label}: raw control {character!r}")
        for codepoint in UNSAFE_CONTROL_CODEPOINTS:
            character = chr(codepoint)
            self.assertNotIn(character, text, f"{label}: U+{codepoint:04X}")
        for character in text:
            codepoint = ord(character)
            if codepoint < 0x20:
                self.assertIn(character, "\t\n\r", f"{label}: C0 control {codepoint:#x}")
            elif 0x7F <= codepoint <= 0x9F:
                self.fail(f"{label}: C1 control {codepoint:#x}")

    def test_html_export_escapes_canaries_is_inert_and_hides_provider_fields(self):
        with GPT() as fixture:
            fixture.env.update({
                f"XDG_{name.upper()}_HOME": str(fixture.root / f".{name}")
                for name in ("data", "cache", "state")
            })
            fixture.env["TERM_LLM_SKIP_UPDATE_CHECK"] = "1"
            fixture.turns = [[
                {"type": "response.output_item.added", "output_index": 1,
                 "item": {"type": "reasoning", "id": "rs_fixture", "summary": []}},
                {"type": "response.reasoning_summary_text.delta",
                 "output_index": 1, "summary_index": 0,
                 "delta": REASONING_SUMMARY_CANARY},
                {"type": "response.output_text.delta", "output_index": 0,
                 "delta": ASSISTANT_REPLY},
                {"type": "response.output_item.done", "output_index": 1,
                 "item": {"type": "reasoning", "id": "rs_fixture",
                          "encrypted_content": REASONING_OPAQUE_CANARY,
                          "summary": [{"type": "summary_text",
                                       "text": REASONING_SUMMARY_CANARY}]}},
                {"type": "response.completed", "response": {
                    "id": "resp_fixture", "status": "completed",
                    "usage": {"input_tokens": 2, "output_tokens": 3}}},
            ]]

            db = fixture.root / "html-export.db"
            seeded = fixture.run(
                "ask", "--session-db", db, "-m", SYSTEM_CANARY, USER_CANARY
            )
            self.assertEqual(seeded.returncode, 0, seeded.stderr)
            self.assertEqual(len(fixture.requests), 1, "ask did not complete once")
            self.assertIn(SYSTEM_CANARY, json.dumps(fixture.requests[0]))
            self.assertIn("VISIBLE_USER_MARKUP_CANARY_26",
                          json.dumps(fixture.requests[0]))
            for marker in (SYSTEM_CANARY, REASONING_SUMMARY_CANARY,
                           REASONING_OPAQUE_CANARY, fixture.token):
                self.assertNotIn(marker, seeded.stdout.decode("utf-8"),
                                 "ask displayed hidden provider data")

            shown = fixture.run(
                "--session-db", db, "sessions", "show", "--json", "#1"
            )
            self.assertEqual(shown.returncode, 0, shown.stderr)
            shown_text = shown.stdout.decode("utf-8")
            detail = json.loads(shown_text)
            self.assertEqual(
                [(message["role"], message["text_content"])
                 for message in detail["messages"]],
                [("user", USER_CANARY), ("assistant", ASSISTANT_EXPECTED)],
            )
            for marker in (SYSTEM_CANARY, REASONING_SUMMARY_CANARY,
                           REASONING_OPAQUE_CANARY, fixture.token,
                           "OSC_CONTROL_DROPPED_CANARY_26"):
                self.assertNotIn(marker, shown_text)
            self.assert_no_controls(shown_text, "saved transcript")

            traffic = self.provider_traffic(fixture)
            output = fixture.root / "Saved-Transcript.HtMl"
            exported = fixture.run(
                "--session-db", db, "sessions", "export", "#1", str(output),
                "--include-system", "--include-reasoning",
                "--include-raw-reasoning", "--include-audio",
            )
            self.assertEqual(exported.returncode, 0, exported.stderr)
            self.assertEqual(self.provider_traffic(fixture), traffic,
                             "sessions export contacted the provider")
            self.assertEqual(
                exported.stdout.decode("utf-8"),
                f"Exported 2 messages to {output}\n",
            )
            self.assertTrue(output.is_file(), output)
            html = output.read_text(encoding="utf-8")
            diagnostics = exported.stdout + exported.stderr
            for marker in (SYSTEM_CANARY, REASONING_SUMMARY_CANARY,
                           REASONING_OPAQUE_CANARY, fixture.token):
                self.assertNotIn(marker, html, "HTML leaked hidden provider data")
                self.assertNotIn(marker.encode("utf-8"), diagnostics,
                                 "export diagnostics leaked hidden provider data")
            self.assert_no_controls(html, "HTML export")

            audit = HTMLAudit()
            audit.feed(html)
            audit.close()
            decoded_pre = "".join(audit.pre_text)
            self.assertIn(USER_CANARY, decoded_pre,
                          "user markup was not preserved as escaped text in <pre>")
            self.assertIn(ASSISTANT_EXPECTED, decoded_pre,
                          "assistant text was not preserved in <pre>")
            self.assertIn("Original **Markdown** and `inline code` stay literal.",
                          decoded_pre)
            self.assertNotIn("GT_USER_ESCAPE_CANARY_26>", html,
                             "literal '>' from transcript was not HTML escaped")
            self.assertNotIn("OSC_CONTROL_DROPPED_CANARY_26", html)

            lowered = html.lower()
            for unescaped in (
                "<fake-markup",
                "<script",
                "<img",
                "<link",
                "<iframe",
                "<svg",
                "<object",
                "<embed",
                "<form",
                "<button",
                '<meta http-equiv="refresh" content="0;url=//assistant-refresh',
            ):
                self.assertNotIn(unescaped, lowered,
                                 f"canary markup was not escaped: {unescaped!r}")

            for tag in audit.tags:
                self.assertNotIn(tag, ACTIVE_OR_RESOURCE_TAGS,
                                 f"HTML contains active/resource element <{tag}>")

            for tag, attrs in audit.elements:
                for name, value in attrs:
                    self.assertFalse(name.startswith("on"),
                                     f"event handler attribute {name!r}")
                    self.assertNotIn(name, RESOURCE_ATTRIBUTES,
                                     f"resource attribute {name!r} on <{tag}>")
                    if name == "href":
                        self.assertTrue(
                            value.startswith("#"),
                            f"external href reference {value!r} on <{tag}>",
                        )
                    if tag == "meta" and name == "http-equiv":
                        self.assertNotEqual(value.strip().lower(), "refresh",
                                            "meta refresh is active")
                    lowered_value = value.lower()
                    for marker in ("resource-canary", "javascript:", "data:",
                                   "file:", "ftp:", "@import", "url("):
                        self.assertNotIn(marker, lowered_value,
                                         f"resource reference in {name!r}")
                    if name == "style":
                        self.assertNotIn("@import", lowered_value)
                        self.assertNotIn("url(", lowered_value)
                        self.assertNotIn("expression(", lowered_value)

            css = "".join(audit.style_text).lower()
            for forbidden in ("@import", "url(", "expression(", "javascript:",
                              "data:", "file:", "ftp:", "http:", "https:", "//"):
                self.assertNotIn(forbidden, css,
                                 f"CSS contains resource reference {forbidden!r}")


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        sys.exit(f"usage: python3 -B {sys.argv[0]} ./term-llm [unittest options]")
    # Keep sys.argv[1] intact: chatgpt_driver resolves it as the executable.
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])
