import json
import sys

from web_fixture import Web


def test_provider_override(binary):
    model = "my-model:9b"
    with Web(binary, "-p", f"ollama:{model}") as web:
        status, _, body = web.get("/ui/v1/models")
        assert status == 200, (status, body)
        model_ids = [entry["id"] for entry in json.loads(body)["data"]]
        assert model in model_ids and "tiny" not in model_ids, model_ids

        status, _, body = web.get("/ui/v1/providers")
        assert status == 200, (status, body)
        providers = json.loads(body)["data"]
        defaults = [entry for entry in providers if entry["is_default"]]
        assert len(defaults) == 1, providers
        provider = defaults[0]
        assert provider["name"] == "ollama", provider
        assert provider["default_model"] == model, provider
        assert model in provider["models"], provider


if __name__ == "__main__":
    test_provider_override(sys.argv[1])
