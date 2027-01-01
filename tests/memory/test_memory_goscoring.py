import json
import sys

from memory_fixture import Lab


def ranked_paths(lab, query, go):
    rows = json.loads(lab.run("search", query, "--bm25-only", "--json", go=go))
    assert isinstance(rows, list), rows
    for row in rows:
        assert row["agent"] == "alpha", row
        assert isinstance(row["snippet"], str), row
        assert type(row["score"]) in (int, float), row
    return [row["path"] for row in rows]


def main():
    with Lab(sys.argv[1]) as l:
        if not l.go:
            print("SKIP: Go binary unavailable")
            return

        prefix = "fragments/demo/"
        # Keep the ASCII matches the same length but vary term frequency.
        for name, content in (
            ("a-weak", "quartz cedar spruce willow"),
            ("z-strong", "quartz quartz quartz maple"),
            ("m-middle", "quartz quartz spruce willow"),
            ("unicode", "東京 synthetic landmark"),
            ("distractor", "fictional weather station"),
        ):
            l.run("fragments", "add", prefix + name + ".md", "--content", content, go=True)

        for query, names in (
            ("quartz", ["z-strong", "m-middle", "a-weak"]),
            ("東京", ["unicode"]),
        ):
            expected = [prefix + name + ".md" for name in names]
            go_paths = ranked_paths(l, query, go=True)
            assert go_paths == expected, (query, go_paths, expected)
            blood_paths = ranked_paths(l, query, go=False)
            assert blood_paths == go_paths, (query, blood_paths, go_paths)


if __name__ == "__main__":
    main()
