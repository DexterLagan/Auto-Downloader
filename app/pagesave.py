"""Save a web page as a PDF and/or one self-contained HTML file.

PDF: Chromium's own print-to-PDF. HTML: Chromium's MHTML snapshot of the page as it looks after its scripts ran, turned into
a single .html file with the stylesheets and images inlined. The saved HTML has no scripts, frames or plug-ins in it and carries
a Content-Security-Policy that blocks scripts, so opening it later cannot run anything. The browser session's domain allowlist
applies while the page loads, and the saved files go through size, signature, SHA-256 and ClamAV checks like any download."""
import base64
import html as htmlmod
import json
import re
import shutil
import time
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
from pathlib import Path
from urllib.parse import urldefrag, urljoin

from . import config, settings
from .verify import Check, Verdict, clamav_check, sha256_file

MAX_RESOURCE = 8 * 1024 * 1024   # a single image or font bigger than this stays a link
MAX_EMBED_TOTAL = 60 * 1024 * 1024
BOT_TITLE = re.compile(r"just a moment|attention required|access denied|are you a robot|captcha|verify you are human", re.I)
SKIP_REF = ("data:", "#", "javascript:", "about:", "mailto:", "tel:", "cid:", "blob:")


# --- loading the page ----------------------------------------------------------------------------------------
def load_page(sess, url: str) -> str:
    """Open `url` in the session's browser and wait for it to settle. Returns the page title."""
    ok, reason = sess.allow.check(url)
    if not ok:
        raise ValueError(f"{url} refused: {reason}")
    page = sess.page
    try:
        resp = page.goto(url, timeout=60_000, wait_until="domcontentloaded")
    except Exception as e:
        if "Download is starting" in str(e):
            raise ValueError("that address is a file, not a web page: queue it as a normal download instead") from None
        raise
    if resp is not None and resp.status >= 400:
        raise ValueError(f"the site answered HTTP {resp.status}")
    for state, ms in (("load", 20_000), ("networkidle", 8_000)):
        try:
            page.wait_for_load_state(state, timeout=ms)
        except Exception:
            pass
    title = page.title() or ""
    if BOT_TITLE.search(title):
        raise ValueError(f"a bot check ({title!r}) is in the way; nothing was saved")
    # scroll down once so lazily loaded images and sections are fetched, then back to the top
    try:
        page.evaluate("""async () => {
            let y = 0;
            for (let i = 0; i < 40 && y < document.documentElement.scrollHeight; i++) {
                y += innerHeight * 0.9; scrollTo(0, y); await new Promise(r => setTimeout(r, 250));
            }
            scrollTo(0, 0); await new Promise(r => setTimeout(r, 300));
        }""")
    except Exception:
        pass
    sess.snap("saving the page")
    return title


# --- PDF -----------------------------------------------------------------------------------------------------
def save_pdf(sess, dest: Path):
    sess.page.emulate_media(media="screen")
    sess.page.pdf(path=str(dest), format="A4", print_background=True,
                  margin={"top": "10mm", "bottom": "10mm", "left": "8mm", "right": "8mm"})


# --- HTML (from an MHTML snapshot) ---------------------------------------------------------------------------
def _norm(url: str) -> str:
    return urldefrag(url.strip())[0]


MAX_FETCHES = 250  # images, fonts and stylesheets the snapshot did not include are fetched one by one, up to this many


class _Inliner:
    def __init__(self, parts: dict, page_url: str, fetch=None):
        self.parts, self.page_url, self.budget, self.fetch = parts, page_url, MAX_EMBED_TOTAL, fetch
        self.embedded = self.linked = self.fetched = 0

    def find(self, ref: str, base: str):
        ref = htmlmod.unescape(ref.strip())
        if ref.lower().startswith("cid:"):  # Chromium points the snapshot's stylesheets and frames at cid: names
            return self.parts.get(ref), ref
        if not ref or ref.lower().startswith(SKIP_REF):
            return None, ref
        absolute = urljoin(base, ref)
        key = _norm(absolute)
        part = self.parts.get(key)
        if part is None and self.fetch and absolute.lower().startswith(("http://", "https://")) and self.fetched < MAX_FETCHES:
            self.fetched += 1
            got = self.fetch(absolute)  # the snapshot does not hold every image: ask the site for it (allowlist applies)
            if got:
                part = self.parts[key] = (got[0], got[1], None)
        return part, absolute

    def data_uri(self, ref: str, base: str, kinds=("image/", "font/", "application/font", "application/x-font", "application/vnd.ms-fontobject")) -> str:
        """A data: address for a resource we hold, else the absolute address (so the page still works online)."""
        part, absolute = self.find(ref, base)
        if part is None:
            return absolute if absolute.lower().startswith(("http://", "https://")) else ref
        ctype, payload, _ = part
        if not ctype.startswith(kinds) or len(payload) > MAX_RESOURCE or len(payload) > self.budget:
            self.linked += 1
            return absolute
        self.budget -= len(payload)
        self.embedded += 1
        return f"data:{ctype};base64,{base64.b64encode(payload).decode('ascii')}"

    def css(self, text: str, base: str, depth: int = 0) -> str:
        def imp(m):
            part, _ = self.find(m.group(1), base)
            if part and part[0] == "text/css" and depth < 3:
                return self.css(part[1].decode(part[2] or "utf-8", "replace"), urljoin(base, htmlmod.unescape(m.group(1))), depth + 1)
            return m.group(0)
        text = re.sub(r"""@import\s+(?:url\(\s*)?["']?([^"')\s;]+)["']?\s*\)?[^;]*;""", imp, text)
        return re.sub(r"""url\(\s*(["']?)([^"')]+?)\1\s*\)""",
                      lambda m: f'url("{self.data_uri(m.group(2), base)}")', text)


def mhtml_to_html(raw: bytes, page_url: str, fetch=None) -> tuple[str, dict]:
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    parts, main = {}, None
    for part in msg.walk():
        if part.is_multipart():
            continue
        payload = part.get_payload(decode=True) or b""
        ctype, loc = part.get_content_type(), part.get("Content-Location")
        if main is None and ctype == "text/html":
            main = payload.decode(part.get_content_charset() or "utf-8", "replace")
            continue
        if loc:
            parts[_norm(str(loc))] = (ctype, payload, part.get_content_charset())
    if main is None:
        raise ValueError("the browser returned no HTML for this page")
    inl = _Inliner(parts, page_url, fetch)
    base = page_url
    m = re.search(r"<base\b[^>]*\bhref\s*=\s*([\"'])(.*?)\1", main, re.I | re.S)
    if m:
        base = urljoin(page_url, htmlmod.unescape(m.group(2)))
    main = re.sub(r"<base\b[^>]*>", "", main, flags=re.I)
    # nothing in the saved file may run or load other documents
    for tag in ("script", "iframe", "object", "embed", "frame", "frameset", "applet"):
        main = re.sub(rf"<{tag}\b.*?</{tag}\s*>", "", main, flags=re.I | re.S)
        main = re.sub(rf"<{tag}\b[^>]*>", "", main, flags=re.I)
    main = re.sub(r"""\son[a-z]+\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)""", "", main, flags=re.I)
    main = re.sub(r"""\s(?:srcset|sizes|integrity|nonce)\s*=\s*(?:"[^"]*"|'[^']*')""", "", main, flags=re.I)
    main = re.sub(r"""<meta\b[^>]*(?:charset|http-equiv\s*=\s*["']?(?:content-type|content-security-policy|refresh))[^>]*>""",
                  "", main, flags=re.I)

    def link_tag(m):
        tag = m.group(0)
        rel = (re.search(r"""\brel\s*=\s*["']?([^"'>]+)""", tag, re.I) or [None, ""])[1].lower()
        href = re.search(r"""\bhref\s*=\s*(["'])(.*?)\1""", tag, re.I | re.S)
        if "stylesheet" in rel and href:
            part, absolute = inl.find(href.group(2), base)
            if part and part[0] == "text/css":
                return "<style>" + inl.css(part[1].decode(part[2] or "utf-8", "replace"), absolute) + "</style>"
            return "" if absolute.lower().startswith("cid:") else tag
        if re.search(r"icon", rel) and href:
            return tag.replace(href.group(0), f'href="{inl.data_uri(href.group(2), base)}"')
        return "" if re.search(r"preload|prefetch|modulepreload|dns-prefetch|preconnect|manifest", rel) else tag
    main = re.sub(r"<link\b[^>]*>", link_tag, main, flags=re.I)
    main = re.sub(r"(<style\b[^>]*>)(.*?)(</style>)", lambda m: m.group(1) + inl.css(m.group(2), base) + m.group(3),
                  main, flags=re.I | re.S)
    main = re.sub(r"""(\sstyle\s*=\s*)(["'])(.*?)\2""", lambda m: m.group(1) + m.group(2) + inl.css(m.group(3), base).replace(m.group(2), "&quot;" if m.group(2) == '"' else "&#39;") + m.group(2),
                  main, flags=re.I | re.S)
    main = re.sub(r"""(\s(?:src|poster|data-src)\s*=\s*)(["'])(.*?)\2""",
                  lambda m: f"{m.group(1)}{m.group(2)}{inl.data_uri(m.group(3), base)}{m.group(2)}", main, flags=re.I | re.S)

    def anchor(m):  # links keep pointing at the real pages
        ref = htmlmod.unescape(m.group(3).strip())
        if not ref or ref.lower().startswith(SKIP_REF):
            return m.group(0)
        return f"{m.group(1)}{m.group(2)}{htmlmod.escape(urljoin(base, ref), quote=True)}{m.group(2)}"
    main = re.sub(r"""(\shref\s*=\s*)(["'])(.*?)\2""", anchor, main, flags=re.I | re.S)

    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    head = ('<meta charset="utf-8">'
            '<meta http-equiv="Content-Security-Policy" content="script-src \'none\'; object-src \'none\'; frame-src \'none\'">'
            f"<!-- Saved from {htmlmod.escape(page_url.replace('--', '- -'))} on {stamp} by Auto-Downloader -->")
    if re.search(r"<head\b[^>]*>", main, re.I):
        main = re.sub(r"(<head\b[^>]*>)", lambda m: m.group(1) + head, main, count=1, flags=re.I)
    elif re.search(r"<html\b[^>]*>", main, re.I):
        main = re.sub(r"(<html\b[^>]*>)", lambda m: m.group(1) + "<head>" + head + "</head>", main, count=1, flags=re.I)
    else:
        main = f"<!DOCTYPE html><html><head>{head}</head><body>{main}</body></html>"
    return main, {"embedded": inl.embedded, "left_as_links": inl.linked, "fetched": inl.fetched}


def save_html(sess, dest: Path) -> dict:
    cdp = sess.ctx.new_cdp_session(sess.page)
    try:
        data = cdp.send("Page.captureSnapshot", {"format": "mhtml"})["data"]
    finally:
        try:
            cdp.detach()
        except Exception:
            pass
    wanted = ("image/", "font/", "text/css", "application/font", "application/x-font", "application/vnd.ms-fontobject")

    def fetch(url: str):
        if not sess.allow.check(url)[0]:
            return None
        try:
            resp = sess.ctx.request.get(url, timeout=15_000, headers={"Referer": sess.page.url})
            if resp.status in (429, 503):  # the site asks for a pause: wait as long as it says (at most 10 s), then try once more
                wait = resp.headers.get("retry-after", "")
                time.sleep(min(float(wait), 10.0) if wait.replace(".", "", 1).isdigit() else 3.0)
                resp = sess.ctx.request.get(url, timeout=15_000, headers={"Referer": sess.page.url})
            ctype = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
            if not resp.ok or not ctype.startswith(wanted) or int(resp.headers.get("content-length") or 0) > MAX_RESOURCE:
                return None
            body = resp.body()
            return (ctype, body) if len(body) <= MAX_RESOURCE else None
        except Exception:
            return None

    text, stats = mhtml_to_html(data.encode("utf-8", "surrogateescape"), sess.page.url, fetch)
    dest.write_text(text, encoding="utf-8")
    return stats


# --- checking and filing -------------------------------------------------------------------------------------
def check_page_file(path: Path, fmt: str, max_bytes: float) -> Verdict:
    v = Verdict()
    size = path.stat().st_size
    v.add("extension", "pass" if path.suffix.lower() == "." + fmt else "fail", path.suffix)
    v.add("size", "pass" if 0 < size <= max_bytes else "fail", f"{size / 1024 / 1024:.1f} MB")
    with open(path, "rb") as f:
        head = f.read(4096)
    if fmt == "pdf":
        ok = head.startswith(b"%PDF-")
        v.add("signature", "pass" if ok else "fail", "PDF header" if ok else "no PDF header")
    else:
        low = head.lower()
        ok = b"<html" in low or b"<!doctype html" in low
        v.add("signature", "pass" if ok else "fail", "HTML document" if ok else "no HTML document marker")
        text = path.read_text(encoding="utf-8", errors="replace").lower()
        scripty = bool(re.search(r"<script\b", text))
        v.add("no scripts", "fail" if scripty else "pass", "a <script> tag is still in the file" if scripty else "no scripts in the file")
    v.sha256 = sha256_file(path)
    v.add("sha256", "pass", v.sha256)  # recorded, not compared: a page has no published checksum
    v.checks.append(clamav_check(path))
    return v


def _file_name(title: str, url: str, fmt: str) -> str:
    base = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", title or "").strip(" ._") or re.sub(r"\W+", "_", url.split("//")[-1])[:60]
    return f"{base[:90]}.{fmt}"


def save_job(sess, job: dict, formats: str) -> dict:
    """Load the job's address, save each requested format into quarantine, verify, and file the results.
    Returns a record with the outcome ('verified' or 'needs_review'), the files and the reasons."""
    url = job["hint_url"]
    title = load_page(sess, url)
    shown = title or job["title"]
    cap = settings.load()["max_download_gb"] * 1e9
    stamp, files, reasons, notes = int(time.time()), [], [], {}
    for fmt in formats.split(","):
        quarantined = config.QUARANTINE_DIR / f"{stamp}_{_file_name(shown, url, fmt)}"
        if fmt == "pdf":
            save_pdf(sess, quarantined)
        else:
            notes["html"] = save_html(sess, quarantined)
        verdict = check_page_file(quarantined, fmt, cap)
        ok = verdict.verified
        final = (config.LIBRARY_DIR if ok else config.REVIEW_DIR) / re.sub(r"^\d+_", "", quarantined.name)
        final = _unique(final)
        shutil.move(str(quarantined), final)
        why = [f"{c.name}: {c.detail}" for c in verdict.failures]
        reasons += [f"{fmt}: {w}" for w in why]
        files.append({"format": fmt, "file": str(final), "ok": ok, "sha256": verdict.sha256,
                      "checks": [c.__dict__ for c in verdict.checks]})
        final.with_suffix(final.suffix + ".json").write_text(json.dumps(
            {"title": shown, "url": url, "saved_as": fmt, "outcome": "verified" if ok else "needs_review", "sha256": verdict.sha256,
             "time": datetime.now(timezone.utc).isoformat(), "checks": [c.__dict__ for c in verdict.checks],
             "blocked_requests": len(sess.allow.blocked_log)}, indent=2), encoding="utf-8")
    good = all(f["ok"] for f in files)
    summary = ", ".join(f"{f['format'].upper()} {Path(f['file']).name}" for f in files)
    return {"title": shown, "outcome": "verified" if good else "needs_review", "file": files[0]["file"], "files": files,
            "reason": "; ".join(reasons) if reasons else f"saved {summary}", "url": url, "notes": notes}


def _unique(path: Path) -> Path:
    if not path.exists():
        return path
    for n in range(2, 1000):
        cand = path.with_name(f"{path.stem} ({n}){path.suffix}")
        if not cand.exists():
            return cand
    return path.with_name(f"{path.stem} ({int(time.time())}){path.suffix}")
