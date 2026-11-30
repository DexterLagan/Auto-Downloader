"""Day 2 check: offline unit checks, then one live run against the Alpine mirror.

Run from the repo root:  runtime\\python\\python.exe -m app.test_day2
Downloads go to D:\\Auto-Downloads (or AUTODL_ROOT).
"""
import sys

from . import config
from .allowlist import Allowlist
from .fetcher import Session, finish
from .verify import parse_checksum_text, title_score

BAD_SUFFIX = (".sha256", ".sha512", ".asc", ".txt", ".yaml", ".json", ".torrent", "/")


def stub_chooser(title, links):
    """Day 2 stand-in for the model: best token match among file links. Day 3 replaces this with the LLM."""
    best, best_score = None, 0.0
    for l in links:
        if l.href.lower().endswith(BAD_SUFFIX):
            continue
        s = title_score(title, l.filename, l.text)
        if s > best_score:
            best, best_score = l, s
    return best if best_score >= 0.8 else None


def offline_checks():
    a = Allowlist(["example.org"])
    assert a.check("https://example.org/x")[0]
    assert a.check("https://dl.example.org/x")[0]
    assert not a.check("https://evilexample.org/x")[0]          # suffix trick
    assert not a.check("https://example.org.evil.com/x")[0]     # prefix trick
    assert not a.check("https://doubleclick.net/x")[0]          # blocklist
    assert not a.check("ftp://example.org/x")[0]
    assert a.check("data:text/plain,hi")[0]
    h = "a" * 64
    assert parse_checksum_text(f"{h}  foo.iso\n{'b'*64}  bar.iso", "bar.iso") == "b" * 64
    assert parse_checksum_text(f"{h}  foo.iso", "bar.iso") is None   # never guess
    assert parse_checksum_text(f"SHA256 (foo.iso) = {h}", "foo.iso") == h
    assert parse_checksum_text(h, "anything.iso") == h
    assert title_score("Alpine virt 3.24.3 x86_64", "alpine-virt-3.24.3-x86_64.iso") >= 0.95
    assert title_score("Alpine virt 3.24.3 x86_64", "alpine-virt-3.24.2-x86_64.iso") < 0.95
    # a file that is not an ISO, with a wrong hash, must fail signature and sha256
    import tempfile
    from pathlib import Path
    from .verify import verify_file
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "fake-3.iso"
        p.write_bytes(b"not an iso" * 100)
        v = verify_file(p, title="fake 3", link_text="fake", min_mb=None, max_mb=None, expected_sha256="0" * 64)
        failed = {c.name for c in v.failures}
        assert {"signature", "sha256"} <= failed and not v.verified, failed
    print("offline checks: ok")


def live_run():
    base = "https://dl-cdn.alpinelinux.org/alpine/latest-stable/releases/x86_64/"
    s = Session(["dl-cdn.alpinelinux.org"])
    try:
        # 1. A page outside the allowlist must be refused by code, and by the route handler.
        try:
            s.open("https://example.com/")
            print("FAIL: example.com was opened")
            return 1
        except PermissionError as e:
            print("refused (code):", e)
        s.page.set_content("<a href='https://example.com/x.iso'>off-list</a>")
        s.page.evaluate("fetch('https://example.com/x', {mode:'no-cors'}).catch(()=>{})")
        s.page.wait_for_timeout(500)
        assert any("example.com" in u for u, _ in s.allow.blocked_log), "route handler did not block"
        print("refused (route):", s.allow.blocked_log[-1])

        # 2. Real run: list page -> numbered links -> choose -> download -> verify.
        s.open(base)
        links = s.links()
        print(f"{len(links)} links on page; first 3:", [(l.n, l.text) for l in links[:3]])
        title = "Alpine virt 3.24.3 x86_64"
        pick = stub_chooser(title, links)
        if not pick:
            print("no link chosen -> would queue for review")
            return 1
        print(f"chose link {pick.n}: {pick.href}")
        f = s.download(pick)
        print("quarantined:", f, f"{f.stat().st_size/1e6:.1f} MB")
        rec = finish(s, title=title, link=pick, quarantined=f, siblings=links, min_mb=30, max_mb=200)
        print("outcome:", rec["outcome"], "->", rec["file"])
        for c in rec["checks"]:
            print(f"  {c['name']:10} {c['status']:8} {c['detail']}")
        print("blocked requests:", rec["blocked_requests"], "| closed popups:", rec["closed_popups"])
        return 0 if rec["outcome"] == "verified" else 1
    finally:
        s.close()


if __name__ == "__main__":
    offline_checks()
    sys.exit(live_run())
