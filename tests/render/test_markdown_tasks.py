#!/usr/bin/env python3
"""Check Ask task markers: python3 -B tests/render/test_markdown_tasks.py ./term-llm."""

import sys
import unittest

from ask_driver import Ask


class MarkdownTaskEdges(unittest.TestCase):
    def assert_rendered(self, markdown, expected):
        with Ask(turns=[[markdown]], tty=True, gap=0, cols=80, rows=24,
                 env={"NO_COLOR": "1"}) as session:
            self.assertEqual(session.finish(), 0, session.text)
            self.assertEqual(len(session.requests), 1, session.text)
            visible = "\n".join(row.rstrip() for row in session.text.split("\n")).strip("\n")
        self.assertMultiLineEqual(visible, expected)

    def test_only_unescaped_markers_become_tasks(self):
        self.assert_rendered(
            r"""- \[x] escaped opening with \*literal\*
- [x\] escaped closing with \! punctuation
- \[ \]  escaped empty marker
- [x] checked with \[x] literal and \_plain\_
- [ ]  unchecked with \[ ] literal and \# punctuation""",
            """• [x] escaped opening with *literal*
• [x] escaped closing with ! punctuation
• [ ]  escaped empty marker
• [✓] checked with [x] literal and _plain_
• [ ] unchecked with [ ] literal and # punctuation""",
        )

    def test_nested_markers_are_decided_per_item(self):
        self.assert_rendered(
            r"""3. [x] outer with \! punctuation
   - \[x] escaped child with \*literal\*
   - [X] checked child with \[x] literal
     - [ ]  unchecked grandchild with \_plain\_
     - [x\] escaped grandchild with \# punctuation
4. \[x] escaped ordered sibling""",
            """3. [✓] outer with ! punctuation
   • [x] escaped child with *literal*
   • [✓] checked child with [x] literal
     • [ ] unchecked grandchild with _plain_
     • [x] escaped grandchild with # punctuation
4. [x] escaped ordered sibling""",
        )


if __name__ == "__main__":
    # Ask reads the binary path directly from sys.argv[1].
    unittest.main(argv=sys.argv[:1])
