"""Verification of a quarantined file. Files are only read, never opened or executed."""
import difflib
import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

from .config import ALLOWED_EXTENSIONS

CHUNK = 1024 * 1024


@dataclass
class Check:
    name: str
    status: str  # "pass" | "fail" | "skipped"
    detail: str = ""


@dataclass
class Verdict:
    checks: list[Check] = field(default_factory=list)
    sha256: str = ""

    def add(self, name, status, detail=""):
        self.checks.append(Check(name, status, detail))

    @property
    def failures(self):
        return [c for c in self.checks if c.status == "fail"]

    @property
    def verified(self) -> bool:
        return not self.failures


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
    return h.hexdigest()


def parse_checksum_text(text: str, filename: str) -> str | None:
    """Find the sha256 for `filename` in a SHA256SUMS-style text, or a lone hash file.

    Handles 'hash  name', 'hash *name', 'SHA256 (name) = hash', and a bare hash.
    """
    hex64 = r"[0-9a-fA-F]{64}"
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.startswith("#")]
    for ln in lines:
        m = re.fullmatch(rf"({hex64})\s+\*?(.+)", ln)          # 'hash  name' / 'hash *name'
        if m and Path(m.group(2).strip()).name == filename:
            return m.group(1).lower()
        m = re.fullmatch(rf"SHA256 \((.+)\) = ({hex64})", ln)  # BSD style
        if m and Path(m.group(1)).name == filename:
            return m.group(2).lower()
    if len(lines) == 1 and re.fullmatch(hex64, lines[0]):      # bare hash file
        return lines[0].lower()
    return None  # never guess when the file name does not match


def check_signature(path: Path, ext: str) -> Check:
    with open(path, "rb") as f:
        if ext == ".iso":
            f.seek(0x8001)
            ok = f.read(5) == b"CD001"
            return Check("signature", "pass" if ok else "fail", "ISO9660 'CD001' marker" if ok else "no ISO9660 marker")
        head = f.read(8)
    if ext == ".gz":
        ok = head[:2] == b"\x1f\x8b"
    elif ext == ".xz":
        ok = head[:6] == b"\xfd7zXZ\x00"
    elif ext == ".zst":
        ok = head[:4] == b"\x28\xb5\x2f\xfd"
    elif ext == ".bz2":
        ok = head[:3] == b"BZh"
    elif ext == ".zip":
        ok = head[:2] == b"PK"
    else:
        return Check("signature", "skipped", f"no signature rule for {ext}")
    return Check("signature", "pass" if ok else "fail", "magic bytes match" if ok else "magic bytes do not match extension")


def toks(s: str) -> list[str]:
    # split on anything non-alphanumeric, but keep dots between digits (version numbers like 3.24.3)
    return [t for t in re.split(r"[^a-z0-9.]+|(?<!\d)\.|\.(?!\d)", s.lower()) if t]


def title_score(title: str, *candidates: str) -> float:
    """0..1 score of how well the best candidate (filename, link text) covers the title's tokens."""
    want = toks(title)
    if not want:
        return 0.0
    best = 0.0
    for cand in candidates:
        have = toks(cand)
        have_s = " ".join(have)
        hits = 0.0
        for w in want:
            if w in have:
                hits += 1
            else:  # partial credit for near-misses (x86_64 vs x86-64, amd64 vs x86_64 stays a miss)
                hits += max((difflib.SequenceMatcher(None, w, h).ratio() for h in have), default=0) ** 4
        best = max(best, hits / len(want))
    return best


def verify_file(path: Path, *, title: str, link_text: str, min_mb: float | None, max_mb: float | None,
                expected_sha256: str | None, min_title_score: float = 0.8) -> Verdict:
    v = Verdict()
    ext = path.suffix.lower()
    v.add("extension", "pass" if ext in ALLOWED_EXTENSIONS else "fail", ext or "none")

    size_mb = path.stat().st_size / 1024 / 1024
    ok = (min_mb is None or size_mb >= min_mb) and (max_mb is None or size_mb <= max_mb)
    v.add("size", "pass" if ok else "fail", f"{size_mb:.1f} MB (allowed {min_mb}-{max_mb})")

    if ext in ALLOWED_EXTENSIONS:
        v.checks.append(check_signature(path, ext))

    score = title_score(title, path.name, link_text)
    v.add("title", "pass" if score >= min_title_score else "fail", f"score {score:.2f} (need {min_title_score})")

    v.sha256 = sha256_file(path)
    if expected_sha256 is None:
        v.add("sha256", "skipped", "no published checksum found")
    elif v.sha256 == expected_sha256.lower():
        v.add("sha256", "pass", v.sha256)
    else:
        v.add("sha256", "fail", f"got {v.sha256}, expected {expected_sha256.lower()}")

    v.add("clamav", "skipped", "not wired in yet (Week 2)")
    return v
