"""Check that eight concurrent readers get stable static and catalog responses."""

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from web_fixture import Web


PATHS = ("/ui/", "/ui/manifest.webmanifest", "/ui/v1/providers", "/ui/v1/models")
CLIENTS = 8
ROUNDS = 5


def snapshot(web, path):
    status, headers, body = web.get(path)
    assert status == 200, (path, status)
    assert body, path
    return status, headers.get("content-type"), body


def main():
    with Web(sys.argv[1]) as web:
        expected = {path: snapshot(web, path) for path in PATHS}
        for path in PATHS[2:]:
            assert isinstance(json.loads(expected[path][2]), dict), path

        start = Barrier(CLIENTS, timeout=5)

        def read_repeatedly(client):
            start.wait()
            for run in range(ROUNDS):
                for offset in range(len(PATHS)):
                    path = PATHS[(client + run + offset) % len(PATHS)]
                    assert snapshot(web, path) == expected[path], (client, run, path)

        with ThreadPoolExecutor(max_workers=CLIENTS) as pool:
            for _ in pool.map(read_repeatedly, range(CLIENTS)):
                pass


if __name__ == "__main__":
    main()
