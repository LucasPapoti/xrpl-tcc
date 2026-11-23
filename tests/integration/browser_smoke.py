"""Optional browser smoke test: temporary profile, HTTP server and mocked ledger."""

import json
import subprocess
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.request import ProxyHandler, build_opener

from tests.integration.test_web_application import ApplicationTests
from src.pistis.web import api
from src.pistis.web.app import PistisHandler


def main():
    class QuietHandler(PistisHandler):
        def log_message(self, *args):
            pass

        def log_request(self, *args):
            pass
    candidates = [Path("C:/Program Files/Google/Chrome/Application/chrome.exe"),
                  Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe")]
    browser = next((p for p in candidates if p.exists()), None)
    if browser is None:
        raise RuntimeError("Chrome/Edge não encontrado para a verificação opcional.")
    fixture = ApplicationTests()
    fixture.setUp()
    try:
        with tempfile.TemporaryDirectory(prefix="pistis-browser-") as profile:
            with patch.object(api, "Context", return_value=fixture.ctx):
                with ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler) as server:
                    thread = threading.Thread(target=server.serve_forever, daemon=True)
                    thread.start()
                    process = subprocess.Popen([
                        str(browser), "--headless", "--disable-gpu", "--no-first-run",
                        "--disable-background-networking", "--disable-sync", "--disable-component-update",
                        "--remote-debugging-port=0", "--user-data-dir=" + profile, "about:blank",
                    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                    try:
                        port_file = Path(profile) / "DevToolsActivePort"
                        deadline = time.monotonic() + 15
                        while not port_file.exists() and time.monotonic() < deadline:
                            time.sleep(.1)
                        port = int(port_file.read_text().splitlines()[0])
                        opener = build_opener(ProxyHandler({}))
                        with opener.open(f"http://127.0.0.1:{port}/json/list") as response:
                            pages = json.load(response)
                        websocket = next(p["webSocketDebuggerUrl"] for p in pages if p["type"] == "page")
                        subprocess.run([
                            "node", str(Path(__file__).with_suffix(".mjs")),
                            f"http://127.0.0.1:{server.server_port}/poc-pistis", websocket,
                        ], check=True, timeout=90)
                    finally:
                        process.terminate()
                        try:
                            process.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(timeout=5)
                        server.shutdown()
                        thread.join()
    finally:
        fixture.doCleanups()


if __name__ == "__main__":
    main()
