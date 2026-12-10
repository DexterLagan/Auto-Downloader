"""Browser session: allowlist-enforced Playwright, numbered link list, download capture, verification."""
import base64
import json
import os
import re
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, quote, urljoin, urlparse

import psutil
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

from . import config, settings
from .allowlist import Allowlist
from .verify import parse_checksum_text, verify_file

# Also reads links inside shadow roots (archive.org builds its pages from web components).
LINK_JS = """() => {
  const found = [];
  const walk = root => {
    root.querySelectorAll('a[href]').forEach(a => found.push(a));
    root.querySelectorAll('*').forEach(e => { if (e.shadowRoot) walk(e.shadowRoot); });
  };
  walk(document);
  return found.map(a => {
    const tr = a.closest('tr');  // result tables list the console, region and size in other cells of the same row
    return {text: (a.innerText || a.title || '').trim().slice(0, 120), href: a.href,
            ctx: tr ? tr.innerText.replace(/\\s+/g, ' ').trim().slice(0, 100) : ''};
  });
}"""

BROWSER_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"

# Sites whose search box is hidden behind menus or scripts: open their results page directly.
SEARCH_URLS = {"archive.org": "https://archive.org/search?query={q}",
               "vimm.net": "https://vimm.net/vault/?p=list&q={q}"}

SEARCH_BOX = ("input[type=search], input[name=q], input[name=query], input[name=search], input[name=s], "
              "input[name=keyword], input[name=searchTerm], input[placeholder*=earch i], input[aria-label*=earch i]")


@dataclass
class Link:
    n: int
    text: str
    href: str
    ctx: str = ""   # the rest of the table row this link sits in (console, region, size), when there is one

    @property
    def filename(self) -> str:
        return Path(urlparse(self.href).path).name


def safe_name(name: str) -> str:
    name = Path(name).name
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name) or "download.bin"


class NotAFile(RuntimeError):
    """The link opened a web page and no download started (button, countdown, form or bot check in the way)."""

    def __init__(self, url: str, title: str):
        super().__init__(f"opened a web page, not a file: {url} ({title[:50]!r}). Downloads there probably need a "
                         f"button, countdown or bot check, which this tool does not click through; open it yourself.")


class DownloadAborted(RuntimeError):
    """The watchdog cancelled a download (stalled, too big, disk nearly full, or out of time)."""


LIVE = {"jpg": b"", "url": "", "title": "", "note": "", "seq": 0, "t": 0.0, "log": []}  # live view, read by web.py


def live_log(text: str):
    LIVE["log"] = (LIVE["log"] + [f"{time.strftime('%H:%M:%S')}  {text}"])[-40:]
    LIVE["seq"] += 1


BROWSER_EXES = {"chrome.exe", "chromium.exe", "headless_shell.exe", "chrome-headless-shell.exe"}
DISK_RESERVE =2 * 1024 ** 3  # always leave this much free on the quarantine drive


def _fmt(n: float) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{n / 1e6:.1f} MB"


def _dir_size(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def _kill_browser():
    """Kill Chromium (and only Chromium) under this process. Playwright then fails the pending download."""
    browsers = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "")).resolve()
    try:
        for c in psutil.Process().children(recursive=True):
            try:
                exe = Path(c.exe()).resolve()
                # by folder, or by name when the folder differs (redirected/virtualised paths); never llama-server
                if browsers in exe.parents or exe.name.lower() in BROWSER_EXES:
                    c.kill()
            except (psutil.Error, OSError):
                pass
    except psutil.Error:
        pass


class _Watchdog(threading.Thread):
    """Watches the browser's private temp folder while a download runs; cancels it if it stalls or breaks a limit.

    Playwright's sync API cannot be used from a second thread, so the watchdog never touches it: it measures files
    on disk and, when a limit is hit, kills the browser process, which makes the blocked download call fail.
    """

    def __init__(self, watch: Path, stall_s: float, max_bytes: float, total_s: float, quarantine: Path):
        super().__init__(daemon=True, name="download-watchdog")
        self.watch, self.stall_s, self.max_bytes, self.total_s, self.quarantine = watch, stall_s, max_bytes, total_s, quarantine
        self.reason = ""
        self.size = 0
        self._halt = threading.Event()  # not `_stop`: Thread already uses that name

    def stop(self):
        self._halt.set()

    def run(self):
        t0 = last_growth = time.time()
        while not self._halt.wait(2):
            size = _dir_size(self.watch)
            now = time.time()
            if size > self.size:
                self.size, last_growth = size, now
            if size > self.max_bytes:
                self.reason = f"download is larger than the allowed {_fmt(self.max_bytes)} ({_fmt(size)} so far)"
            elif now - last_growth > self.stall_s:
                self.reason = f"download stalled: no data for {self.stall_s / 60:.1f} min (stopped at {_fmt(size)})"
            elif now - t0 > self.total_s:
                self.reason = f"download took longer than {self.total_s / 3600:.1f} h"
            elif shutil.disk_usage(self.quarantine).free < DISK_RESERVE:
                self.reason = "disk nearly full: download cancelled to keep 2 GB free"
            if self.reason:
                _kill_browser()
                return


class Session:
    """One browser context bound to one allowlist. Close any tab the harness did not open."""

    def __init__(self, domains, headless=True):
        self.allow = Allowlist(domains)
        # Private temp folder: Chromium's in-progress downloads land here, which is what the watchdog measures.
        tmp_root = config.HOME / "data" / "tmp"
        tmp_root.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(prefix="job-", dir=tmp_root))
        saved = {k: os.environ.get(k) for k in ("TEMP", "TMP")}
        os.environ["TEMP"] = os.environ["TMP"] = str(self.tmp)
        try:
            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.launch(headless=headless)
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.ctx = self._browser.new_context(accept_downloads=True)
        self.ctx.route("**/*", self.allow.route_handler)
        self.page = self.ctx.new_page()
        self.closed_popups = 0
        self.ctx.on("page", self._on_new_page)

    def _on_new_page(self, page):
        if page is not self.page:
            self.closed_popups += 1
            page.close()

    def close(self):
        for fn in (self.ctx.close, self._browser.close, self._pw.stop):
            try:
                fn()
            except Exception:  # the browser may already be gone (watchdog kill)
                pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    # --- reading pages -------------------------------------------------
    def open(self, url: str):
        ok, reason = self.allow.check(url)
        if not ok:
            raise PermissionError(f"{url} refused: {reason}")
        # Mirrors are flaky (cdimage.debian.org intermittently answers HTTP 500 with a blank page), so
        # retry 5xx/429, dropped connections and link-less pages with growing back-off.
        last = None
        for attempt in range(6):
            try:
                resp = self.page.goto(url, wait_until="load", timeout=60_000)
                if resp is None or resp.status < 400 or resp.status in (401, 403, 404, 410):
                    self.page.wait_for_selector("a[href]", state="attached", timeout=10_000)
                    self._wait_fragments()
                    self.snap()
                    return
                last = f"HTTP {resp.status}"
            except Exception as e:
                last = str(e).split("\n")[0]
            self.page.wait_for_timeout(min(2000 * 2 ** attempt, 30_000))
        raise RuntimeError(f"could not load {url}: {last}")

    def snap(self, note: str = ""):
        """Publish a small screenshot of the current page for the app's live view. Never raises."""
        try:
            jpg = self.page.screenshot(type="jpeg", quality=70, timeout=5_000)
            LIVE.update(jpg=jpg, url=self.page.url, title=self.page.title()[:120], note=note,
                        seq=LIVE["seq"] + 1, t=time.time())
        except Exception:
            pass

    def _wait_fragments(self, limit_ms=10_000):
        """Some pages (GitHub release assets) fill in their file list after load via <include-fragment>.
        Wait until those have been replaced, so the link list is complete. Needs the site's script host allowed."""
        try:
            self.page.wait_for_function(
                "() => !document.querySelector('include-fragment[src*=\"expanded_assets\"]')", timeout=limit_ms)
        except Exception:
            pass  # not a lazy page, or its scripts are blocked: use what is there

    def search(self, query: str) -> bool:
        """Search the current site: a known results-page URL if we have one, else the page's own search box."""
        host = urlparse(self.page.url).hostname or ""
        for suffix, template in SEARCH_URLS.items():
            if host == suffix or host.endswith("." + suffix):
                try:
                    self.open(template.format(q=quote(query)))
                    return True
                except Exception:
                    break
        for box in self.page.locator(SEARCH_BOX).all():
            try:
                if not box.is_visible():
                    continue
                box.fill(query, timeout=5_000)
                box.press("Enter", timeout=5_000)
                self.page.wait_for_load_state("load", timeout=30_000)
                self.page.wait_for_timeout(1500)  # results of script-driven sites arrive just after load
                try:
                    self.page.wait_for_selector("a[href]", state="attached", timeout=10_000)
                except Exception:
                    pass
                self._wait_fragments()
                self.snap("after searching the site")
                return True
            except Exception:
                continue
        return False

    def brave_results(self, query: str, limit=15) -> list[Link]:
        """Brave Search results (real target addresses, no redirect links). Empty if Brave refuses or its page has changed."""
        self.page.set_extra_http_headers({"User-Agent": BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"})
        url = "https://search.brave.com/search?q=" + quote(query) + "&source=web"
        if not self.allow.check(url)[0]:
            return []
        resp = self.page.goto(url, wait_until="load", timeout=30_000)  # no retries: if Brave says no, Bing is the fallback
        if resp is not None and resp.status >= 400:
            return []
        self.page.wait_for_selector("div.snippet[data-pos]", state="attached", timeout=8_000)
        self.snap()
        rows = self.page.evaluate("""() => [...document.querySelectorAll('div.snippet[data-pos] a[href^="http"]')].map(a => {
            if (/(^|\\.)brave\\.com$/.test(a.hostname)) return null;
            const box = a.closest('div.snippet') || a.parentElement;
            const t = ((a.querySelector('.title, [class*=title]') || a).textContent || '').split('\\n').map(x => x.trim()).find(x => x.length > 3) || '';
            const d = ((box.querySelector('.description') || {}).textContent || '').replace(/\\s+/g, ' ').trim();
            return [a.href, t.slice(0, 80), d.slice(0, 140)]; }).filter(Boolean)""")
        out, seen = [], set()
        for u, title, snippet in rows:
            u = u.split("#")[0]
            host = urlparse(u).hostname or ""
            if u in seen or not self.allow.check(u)[0] or host.endswith("brave.com"):
                continue
            seen.add(u)
            out.append(Link(len(out) + 1, f"{title[:70]}  ({host})", u, snippet))
        return out[:limit]

    def web_results(self, query: str, limit=15) -> list[Link]:
        """Web search results for `query`: Brave first (clean results), Bing if Brave gives nothing."""
        try:
            found = self.brave_results(query, limit)
            if found:
                return found
        except Exception:
            pass  # rate limited or unreachable: fall back
        return self._bing_results(query, limit)

    def _bing_results(self, query: str, limit=15) -> list[Link]:
        """Bing results for `query` as links to the real target pages (Bing wraps them in redirect links)."""
        self.open("https://www.bing.com/search?q=" + quote(query))
        rows = self.page.evaluate("""() => [...document.querySelectorAll('li.b_algo')].map(li => {
            const a = li.querySelector('h2 a');
            return a ? [a.href, (li.querySelector('h2').textContent || '').trim(),
                        ((li.querySelector('.b_caption p, p.b_lineclamp2, p') || {}).textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 140)] : null; }).filter(Boolean)""")
        out, seen = [], set()
        for href, title, snippet in rows:
            u = parse_qs(urlparse(href).query).get("u", [""])[0]
            if u.startswith("a1"):  # Bing's redirect carries the target as 'a1' + base64url
                try:
                    u = base64.urlsafe_b64decode(u[2:] + "=" * (-len(u[2:]) % 4)).decode("utf8")
                except Exception:
                    continue
            else:
                u = href
            u = u.split("#")[0]
            if u in seen or not self.allow.check(u)[0] or (urlparse(u).hostname or "").endswith("bing.com"):
                continue
            seen.add(u)
            out.append(Link(len(out) + 1, f"{title[:70]}  ({urlparse(u).hostname})", u, snippet))
        return out[:limit]

    def links(self) -> list[Link]:
        """Numbered, de-duplicated, allowlist-filtered link list. This is all the model ever sees."""
        seen, out = set(), []
        for item in self.page.evaluate(LINK_JS):
            href = item["href"].split("#")[0]
            if href in seen or not self.allow.check(href)[0] or href == self.page.url:
                continue
            seen.add(href)
            out.append(Link(len(out) + 1, item["text"], href, item.get("ctx", "")))
        return out  # callers trim to config.MAX_PAGE_LINKS when building a prompt

    def fetch_text(self, url: str, limit=200_000) -> str | None:
        """Fetch a small text file (checksum list). Allowlist is checked first; request skips page routing."""
        ok, _ = self.allow.check(url)
        if not ok:
            return None
        for _ in range(5):  # follow redirects by hand so every hop is checked against the allowlist
            resp = self.ctx.request.get(url, timeout=60_000, max_redirects=0)
            if 300 <= resp.status < 400 and resp.headers.get("location"):
                url = urljoin(url, resp.headers["location"])
                if not self.allow.check(url)[0]:
                    self.allow.blocked_log.append((url, "redirect out of allowlist"))
                    return None
                continue
            return resp.text()[:limit] if resp.ok else None
        return None

    # --- downloading ---------------------------------------------------
    def download(self, link: Link, max_bytes: float | None = None) -> Path:
        """Click-free download: navigate the page to the link and capture the download event.

        A watchdog cancels it (DownloadAborted) if it stalls, passes `max_bytes` / the configured size limit,
        runs too long, or would fill the disk.
        """
        ok, reason = self.allow.check(link.href)
        if not ok:
            raise PermissionError(f"{link.href} refused: {reason}")
        if shutil.disk_usage(config.QUARANTINE_DIR).free < DISK_RESERVE:
            raise DownloadAborted("not enough free disk space to start a download (2 GB must stay free)")
        st = settings.load()
        cap = min(st["max_download_gb"] * 1e9, max_bytes) if max_bytes else st["max_download_gb"] * 1e9
        try:
            with self.page.expect_download(timeout=20_000) as dl_info:
                try:
                    self.page.goto(link.href, timeout=60_000)
                except Exception as e:  # goto raises 'Download is starting' for file URLs; that is expected
                    if "Download is starting" not in str(e):
                        raise
            dl = dl_info.value
        except PlaywrightTimeout:
            # the page loaded but nothing downloaded: report it as a page, not as a crash
            raise NotAFile(self.page.url, self.page.title() if self.page.url != "about:blank" else "") from None
        dest = config.QUARANTINE_DIR / f"{int(time.time())}_{safe_name(dl.suggested_filename or link.filename)}"
        wd = _Watchdog(self.tmp, st["stall_minutes"] * 60, cap, config.DOWNLOAD_TIMEOUT_S, config.QUARANTINE_DIR)
        wd.start()
        try:
            dl.save_as(dest)  # temp download is deleted when the context closes, so save it out first
            failure = dl.failure()
        except Exception as e:
            dest.unlink(missing_ok=True)
            if wd.reason:
                raise DownloadAborted(wd.reason) from e
            raise
        finally:
            wd.stop()
        if wd.reason:  # limit hit just as the transfer ended
            dest.unlink(missing_ok=True)
            raise DownloadAborted(wd.reason)
        if failure:
            dest.unlink(missing_ok=True)
            raise RuntimeError(f"download failed: {failure}")
        if dest.stat().st_size > cap:  # finished between two watchdog checks
            size = dest.stat().st_size
            dest.unlink(missing_ok=True)
            raise DownloadAborted(f"file is larger than the allowed {_fmt(cap)} ({_fmt(size)})")
        return dest


def find_checksum(session: Session, link: Link, quarantined: Path, siblings: list[Link]) -> tuple[str | None, str]:
    """Look for a published sha256 on the same allowlisted site. Returns (hash, where_from)."""
    orig_name = link.filename
    candidates = [h for h in (link.href + ".sha256", link.href + ".sha256sum")]
    candidates += [urljoin(link.href, "SHA256SUMS"), urljoin(link.href, "sha256sum.txt")]
    candidates += [s.href for s in siblings if s.filename.lower() in ("sha256sums", "sha256sum.txt")]
    for url in dict.fromkeys(candidates):
        text = session.fetch_text(url)
        if text:
            h = parse_checksum_text(text, orig_name)
            if h:
                return h, url
    return None, ""


def finish(session: Session, *, title: str, link: Link, quarantined: Path, siblings: list[Link],
           min_mb=None, max_mb=None, override_sha256=None, force_review=False) -> dict:
    """Verify a quarantined file; move it to library (with JSON record) or review queue."""
    sha, sha_src = (override_sha256, "job override") if override_sha256 else find_checksum(session, link, quarantined, siblings)
    verdict = verify_file(quarantined, title=title, link_text=link.text, min_mb=min_mb, max_mb=max_mb,
                          expected_sha256=sha)
    hashed = any(c.name == "sha256" and c.status == "pass" for c in verdict.checks)
    # policy: unhashed files go to review until a human accepts them; so does anything from an unrestricted
    # web search (a site can publish a matching checksum for its own bad file)
    ok = verdict.verified and hashed and not force_review
    dest_dir = config.LIBRARY_DIR if ok else config.REVIEW_DIR
    final = dest_dir / re.sub(r"^\d+_", "", quarantined.name)
    shutil.move(str(quarantined), final)
    reasons = [f"{c.name}: {c.detail}" for c in verdict.failures]
    if verdict.verified and not hashed:
        reasons.append("no published checksum to verify against")
    if force_review and verdict.verified:
        reasons.append("found by unrestricted web search: check the source before accepting")
    record = {
        "title": title, "outcome": "verified" if ok else "needs_review", "file": str(final),
        "reason": "; ".join(reasons),
        "url": link.href, "link_text": link.text, "sha256": verdict.sha256, "checksum_source": sha_src,
        "time": datetime.now(timezone.utc).isoformat(),
        "checks": [c.__dict__ for c in verdict.checks],
        "blocked_requests": len(session.allow.blocked_log), "closed_popups": session.closed_popups,
    }
    final.with_suffix(final.suffix + ".json").write_text(json.dumps(record, indent=2), encoding="utf-8")
    return record
