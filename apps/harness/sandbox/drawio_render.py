import base64
import functools
import http.server
import json
import sys
import threading
from pathlib import Path

from playwright.sync_api import sync_playwright


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass


drawio, source, target = sys.argv[1], sys.argv[2], sys.argv[3]
server = http.server.ThreadingHTTPServer(
    ("127.0.0.1", 0), functools.partial(_Quiet, directory=drawio)
)
threading.Thread(target=server.serve_forever, daemon=True).start()
with sync_playwright() as playwright:
    browser = playwright.chromium.launch()
    page = browser.new_page(viewport={"width": 4000, "height": 4000})
    page.goto(
        f"http://127.0.0.1:{server.server_port}/export3.html", wait_until="networkidle"
    )
    page.add_script_tag(url="js/stencils.min.js")
    page.add_script_tag(path=str(Path(__file__).with_name("drawio_measure.js")))
    result = page.evaluate("xml => zumiMeasure(xml)", Path(source).read_text())
    result["png"] = (
        ""
        if result["error"] is not None
        else base64.b64encode(page.locator("#zumi-diagram").screenshot()).decode()
    )
    browser.close()
server.shutdown()
Path(target).write_text(json.dumps(result))
