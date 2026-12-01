"""Browser session: allowlist-enforced Playwright, numbered link list, download capture, verification."""
import json
import re
import shutil
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse

from playwright.sync_api import sync_playwright

from . import config
from .allowlist import Allowlist
from .verify import parse_checksum_text, verify_file

LINK_JS = """() => [...document.querySelectorAll('a[href]')].map(a => ({text: (a.innerText || a.title || '').trim().slice(0, 120), href: a.href}))"""


@dataclass
class Link:
    n: int
    text: str
    href: str

    @property
    def filename(self) -> str:
        return Path(urlparse(self.href).path).name


def safe_name(name: str) -> str:
    name = Path(name).name
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name) or "download.bin"


class Session:
    """One browser context bound to one allowlist. Close any tab the harness did not open."""

    def __init__(self, domains, headless=True):
        self.allow = Allowlist(domains)
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=headless)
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
        self.ctx.close()
        self._browser.close()
        self._pw.stop()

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
                    return
                last = f"HTTP {resp.status}"
            except Exception as e:
                last = str(e).split("\n")[0]
            self.page.wait_for_timeout(min(2000 * 2 ** attempt, 30_000))
        raise RuntimeError(f"could not load {url}: {last}")

    def links(self) -> list[Link]:
        """Numbered, de-duplicated, allowlist-filtered link list. This is all the model ever sees."""
        seen, out = set(), []
        for item in self.page.evaluate(LINK_JS):
            href = item["href"].split("#")[0]
            if href in seen or not self.allow.check(href)[0] or href == self.page.url:
                continue
            seen.add(href)
            out.append(Link(len(out) + 1, item["text"], href))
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
    def download(self, link: Link) -> Path:
        """Click-free download: navigate the page to the link and capture the download event."""
        ok, reason = self.allow.check(link.href)
        if not ok:
            raise PermissionError(f"{link.href} refused: {reason}")
        with self.page.expect_download(timeout=60_000) as dl_info:
            try:
                self.page.goto(link.href, timeout=60_000)
            except Exception as e:  # goto raises 'Download is starting' for file URLs; that is expected
                if "Download is starting" not in str(e):
                    raise
        dl = dl_info.value
        dest = config.QUARANTINE_DIR / f"{int(time.time())}_{safe_name(dl.suggested_filename or link.filename)}"
        dl.save_as(dest)  # temp download is deleted when the context closes, so save it out first
        if dl.failure():
            raise RuntimeError(f"download failed: {dl.failure()}")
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
           min_mb=None, max_mb=None, override_sha256=None) -> dict:
    """Verify a quarantined file; move it to library (with JSON record) or review queue."""
    sha, sha_src = (override_sha256, "job override") if override_sha256 else find_checksum(session, link, quarantined, siblings)
    verdict = verify_file(quarantined, title=title, link_text=link.text, min_mb=min_mb, max_mb=max_mb,
                          expected_sha256=sha)
    hashed = any(c.name == "sha256" and c.status == "pass" for c in verdict.checks)
    ok = verdict.verified and hashed  # policy: unhashed files go to review until a human accepts them
    dest_dir = config.LIBRARY_DIR if ok else config.REVIEW_DIR
    final = dest_dir / re.sub(r"^\d+_", "", quarantined.name)
    shutil.move(str(quarantined), final)
    reasons = [f"{c.name}: {c.detail}" for c in verdict.failures]
    if verdict.verified and not hashed:
        reasons.append("no published checksum to verify against")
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
