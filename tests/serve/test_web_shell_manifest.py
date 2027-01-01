import json
import sys
from urllib.parse import urljoin

from web_fixture import Web


if __name__ == "__main__":
    with Web(sys.argv[1]) as w:
        manifest_path = "/ui/manifest.webmanifest"
        status, _, body = w.get(manifest_path)
        assert status == 200, status
        manifest = json.loads(body)
        assert isinstance(manifest, dict), manifest

        png_icons = [
            icon["src"] for icon in manifest.get("icons", [])
            if icon.get("type") == "image/png" or icon.get("src", "").endswith(".png")
        ]
        assert png_icons, "manifest does not declare a PNG icon"
        icon_path = urljoin(manifest_path, png_icons[0])
        status, headers, body = w.get(icon_path)
        assert status == 200, (icon_path, status)
        assert headers.get("content-type", "").partition(";")[0] == "image/png", headers
        assert body.startswith(b"\x89PNG\r\n\x1a\n"), icon_path
