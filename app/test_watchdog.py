"""Offline test of the download watchdog against a local server (no internet needed).

Run from the repo root:  runtime\\python\\python.exe -m app.test_watchdog
Uses temporary folders; nothing is written to the real downloads folder.
"""
import os
import shutil
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

tmp = tempfile.mkdtemp(prefix="autodl-wd-")
os.environ["AUTODL_HOME"] = tmp
os.environ["AUTODL_ROOT"] = os.path.join(tmp, "downloads")
os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.join(os.environ.get("AUTODL_REAL_HOME", os.getcwd()), "runtime", "browsers"))

from . import settings  # noqa: E402
from .fetcher import DownloadAborted, Link, Session  # noqa: E402

settings.load = lambda: {"downloads_root": "", "max_download_gb": 0.02, "stall_minutes": 0.15}  # 20 MB, 9 s


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Disposition", f'attachment; filename="{self.path.strip("/")}"')
        try:
            if self.path == "/small.iso":
                self.send_header("Content-Length", str(1 << 20))
                self.end_headers()
                self.wfile.write(b"a" * (1 << 20))
            elif self.path == "/stall.iso":
                self.send_header("Content-Length", str(500 << 20))
                self.end_headers()
                self.wfile.write(b"a" * (2 << 20))
                self.wfile.flush()
                time.sleep(600)
            elif self.path == "/huge.iso":
                self.send_header("Content-Length", str(10 << 30))
                self.end_headers()
                for _ in range(10_000):
                    self.wfile.write(b"a" * (1 << 20))
                    time.sleep(0.01)
        except OSError:
            pass


srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_port}"

results = {}
for name, expect_abort, kw in [("small.iso", False, {}), ("stall.iso", True, {}), ("huge.iso", True, {}),
                               ("small.iso", True, {"max_bytes": 100_000})]:
    s = Session(["127.0.0.1"])
    t0 = time.time()
    try:
        p = s.download(Link(1, name, f"{base}/{name}"), **kw)
        outcome = f"downloaded {p.stat().st_size} bytes"
        aborted = False
    except DownloadAborted as e:
        outcome, aborted = f"aborted after {time.time() - t0:.0f}s: {e}", True
    finally:
        s.close()
    ok = aborted == expect_abort
    results[f"{name} {kw}"] = ok
    print(("PASS " if ok else "FAIL ") + f"{name} {kw} -> {outcome}")

leftover = [f for f in os.listdir(os.path.join(tmp, "downloads", "quarantine"))]
print("quarantine after aborts:", leftover)
tmpdirs = os.listdir(os.path.join(tmp, "data", "tmp"))
print("session temp folders left:", tmpdirs)
srv.shutdown()
shutil.rmtree(tmp, ignore_errors=True)
print("ALL PASS" if all(results.values()) and len(leftover) == 1 and not tmpdirs else "SOMETHING FAILED")
