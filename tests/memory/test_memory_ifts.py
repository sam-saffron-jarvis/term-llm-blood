import json
import sys

from memory_fixture import Lab


with Lab(sys.argv[1]) as l:
    def search(query, agent="alpha", *flags):
        rows = json.loads(l.run("insights", "search", query, "--json", *flags, agent=agent))
        assert isinstance(rows, list), rows
        return [(row["id"], row["agent"], row["content"]) for row in rows]

    old = "Label the marigold trays before moving them."
    new = "Label the nasturtium trays before moving them."
    other = "Count marigold seedlings after transplanting."
    assert search("marigold") == []

    l.run("insights", "add", "--content", old, "--trigger", "greenhouse")
    l.run("insights", "add", "--content", other, agent="beta")
    l.run("insights", "add", "--content", "Check the fern trays for moisture.")

    alpha, = search("marigold")
    beta, = search("marigold", "beta")
    assert alpha[1:] == ("alpha", old), alpha
    assert beta[1:] == ("beta", other), beta
    assert sorted(search("marigold", "")) == sorted([alpha, beta])
    assert search("marigold", "gamma") == []
    assert search("greenhouse") == [alpha]
    assert search("greenhouse", "beta") == []

    l.run("insights", "update", str(alpha[0]), "--content", new)
    updated = (alpha[0], "alpha", new)
    assert search("marigold") == []
    assert search("marigold", "", "--limit", "1") == [beta]
    assert search("nasturtium") == [updated]
    assert search("nasturtium", "beta") == []
    assert search("greenhouse") == [updated]

    l.run("insights", "delete", str(alpha[0]))
    assert search("nasturtium", "") == []
    assert search("greenhouse", "") == []
    assert search("marigold", "") == [beta]
    assert search("marigold") == []
