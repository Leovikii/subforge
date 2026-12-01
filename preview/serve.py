"""Serve the static front-end preview with the installed NiceGUI assets."""

import argparse
import re
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from importlib.util import find_spec
from pathlib import Path
from urllib.parse import urlsplit


PREVIEW = Path(__file__).resolve().parent
VENDOR = {
    "vue.esm-browser.prod.js",
    "quasar.umd.prod.js",
    "quasar.important.prod.css",
    "quasar.unimportant.prod.css",
    "fonts.css",
}


class PreviewHandler(SimpleHTTPRequestHandler):
    def translate_path(self, path):
        name = urlsplit(path).path.lstrip("/")
        if not name:
            name = "subforge-preview.html"
        if name.startswith("vendor/"):
            asset = name.removeprefix("vendor/")
            if asset in VENDOR or re.fullmatch(r"fonts/[0-9a-f]{16}\.woff2", asset):
                return str(self.assets / asset)
        if name in {"subforge-preview.html", "subforge-preview.css", "subforge-preview.js", "workspace.js"}:
            return str(PREVIEW / name)
        return str(PREVIEW / ".missing")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default=8090, type=int)
    args = parser.parse_args()
    nicegui = find_spec("nicegui")
    if nicegui is None:
        parser.error("Install the project's dependencies to provide the NiceGUI assets.")
    PreviewHandler.assets = Path(nicegui.origin).parent / "static"
    with ThreadingHTTPServer(("127.0.0.1", args.port), PreviewHandler) as server:
        print(f"http://127.0.0.1:{server.server_port}/subforge-preview.html", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
