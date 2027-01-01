#!/usr/bin/env python3
"""Check Ask source highlighting: python3 -B tests/render/test_markdown_source.py ./term-llm."""

import re
import unicodedata

from ask_driver import Ask


COLS = 42
BLUE = (102, 217, 239)
GREEN = (166, 226, 46)
YELLOW = (230, 219, 116)
PURPLE = (174, 129, 255)
GRAY = (156, 153, 139)
WRAP_HEAD = "#" + "x" * 40  # 41 cells; the next CJK character needs two.
WRAP_TAIL = "界e\u0301"
UNKNOWN = "SELECT 'unknown', 82"
MARKDOWN = f'''```ruby
 def greet(name)
   puts "hello"
   42
 end
```

```go
func measure(name string) int {{
    return 42 // forty-two
}}
```

```py example.py
 def welcome(name):
     return "hi"
{WRAP_HEAD}{WRAP_TAIL}
```

```SQL
SELECT 'hello', 42 FROM greetings;
```

```not-a-real-source-language
{UNKNOWN}
```

```ruby
puts "{WRAP_TAIL}"'''

# Exact visible source rows and a representative foreground sample on each.
SOURCE = (
    (" def greet(name)", {"def": BLUE, "greet": GREEN}),
    ('   puts "hello"', {'"hello"': YELLOW}),
    ("   42", {"42": PURPLE}),
    (" end", {"end": BLUE}),
    ("func measure(name string) int {", {"func": BLUE, "measure": GREEN, "string": BLUE}),
    ("    return 42 // forty-two", {"return": BLUE, "42": PURPLE, "// forty-two": GRAY}),
    ("}", {}),
    (" def welcome(name):", {"def": BLUE, "welcome": GREEN}),
    ('     return "hi"', {"return": BLUE, '"hi"': YELLOW}),
    (WRAP_HEAD, {WRAP_HEAD: GRAY}),
    (WRAP_TAIL, {WRAP_TAIL: GRAY}),
    ("SELECT 'hello', 42 FROM greetings;", {"SELECT": BLUE, "'hello'": YELLOW, "42": PURPLE}),
    (UNKNOWN, {}),
    (f'puts "{WRAP_TAIL}"', {f'"{WRAP_TAIL}"': YELLOW}),
)
CSI = re.compile(r"\x1b\[([0-?]*)([ -/]*)([@-~])")


def painted_rows(raw):
    """Track effective SGR colors at each character, not escape ordering."""
    fg = bg = None
    saw_color = False
    rows = []
    for line in raw.decode("utf-8").replace("\r", "").split("\n"):
        text, styles = "", []
        start = 0
        for match in CSI.finditer(line):
            part = line[start:match.start()]
            text += part
            styles.extend([(fg, bg)] * len(part))
            start = match.end()
            params, intermediate, final = match.groups()
            if intermediate or final != "m" or re.search(r"[^0-9;:]", params):
                continue  # Cursor operations, keyboard protocol, etc.
            fields = iter(params.split(";"))
            for field in fields:
                code, *subparams = field.split(":")
                code = int(code or "0")
                if code in (38, 48, 58):
                    if subparams:
                        mode, *channels = subparams
                        value = tuple(map(int, channels[-3:])) if mode == "2" else int(channels[-1])
                    else:
                        mode = next(fields)
                        value = tuple(int(next(fields)) for _ in range(3)) if mode == "2" else int(next(fields))
                    saw_color = True
                    if code == 38:
                        fg = value
                    elif code == 48:
                        bg = value
                elif code == 0:
                    fg = bg = None
                elif code == 39:
                    fg = None
                elif code == 49:
                    bg = None
                elif 30 <= code <= 37 or 90 <= code <= 97:
                    saw_color, fg = True, code
                elif 40 <= code <= 47 or 100 <= code <= 107:
                    saw_color, bg = True, code
        text += line[start:]
        styles.extend([(fg, bg)] * (len(line) - start))
        rows.append((text, styles))
    return rows, saw_color


def cell_width(text):
    # The fixture uses ASCII, a CJK wide character, and a combining accent.
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1
               for c in text if not unicodedata.combining(c))


def check_source(raw, *, color):
    rows, saw_color = painted_rows(raw)
    assert saw_color == color, ("expected color" if color else "NO_COLOR emitted color", raw)
    assert not any("```" in text for text, _ in rows), rows

    # Select the rendered source rows, skipping empty/screen-control rows.
    # A single provider delta avoids checking intermediate repaint snapshots.
    actual = [(text, styles) for text, styles in rows if text.strip()]
    visible = [text.rstrip(" ") for text, _ in actual]
    expected_rows = [text for text, _ in SOURCE]
    assert visible == expected_rows, ("source rows", expected_rows, visible)
    for (text, styles), (source, tokens) in zip(actual, SOURCE):
        if not color:
            assert text == source, ("uncolored source should not be padded", text)
            continue
        assert cell_width(text) == COLS, ("source row does not fill terminal", text)
        assert all(bg == 236 for _, bg in styles), ("background gap", text, styles)
        for token, expected in tokens.items():
            start = source.index(token)
            colors = {fg for fg, _ in styles[start:start + len(token)]}
            assert colors == {expected}, (source, token, expected, colors)
        if source == UNKNOWN:
            assert len({fg for fg, _ in styles[:len(source)]}) == 1, (source, styles)


def main():
    for color in (False, True):
        env = {} if color else {"NO_COLOR": "1"}
        with Ask(turns=[[MARKDOWN]], tty=True, gap=0, cols=COLS, env=env) as s:
            assert s.finish() == 0, (s.text, s.stderr)
            assert len(s.requests) == 1 and s.requests[0].get("stream") is True, s.requests
            check_source(s.stdout, color=color)
    print("OK: Ask colors source tokens, fills wrapped rows, and honors NO_COLOR")


if __name__ == "__main__":
    main()
