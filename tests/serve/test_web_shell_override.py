import json
from pathlib import Path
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


def test_provider_display_name(binary):
    """Go handleProviders: a configured name accompanies the provider key."""
    with Web(binary) as web:
        provider = json.loads(web.get("/ui/v1/providers")[2])["data"][0]
        assert provider["display_name"] == "", provider
    web = Web(binary)
    config = Path(web.env["TERM_LLM_CONFIG"])
    config.write_text(config.read_text().replace("    model: tiny\n", '    model: tiny\n    display_name: "Désk"\n'))
    with web:
        provider = json.loads(web.get("/ui/v1/providers")[2])["data"][0]
        assert provider["name"] == "ollama" and provider["display_name"] == "Désk", provider


if __name__ == "__main__":
    test_provider_display_name(sys.argv[1])
    test_provider_override(sys.argv[1])
