import json
import sys

from web_fixture import Web


if __name__ == "__main__":
    with Web(sys.argv[1], "--auth", "none", auth=True) as w:
        status, _, body = w.get("/ui/v1/health")
        assert status == 200, (status, body)
        assert json.loads(body)["status"] == "ok", body

        status, _, body = w.get("/ui/v1/models")
        assert status == 200, (status, body)
        models = json.loads(body)
        assert models["object"] == "list", body
        assert any(model["id"] == "tiny" for model in models["data"]), body
