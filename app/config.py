"""Paths and limits. The downloads root is the only setting outside the repo folder."""
import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# Where runtime\ (llama.cpp, ClamAV, browsers), models\ and data\ live. In a dev checkout that is the repo
# folder; the installed app sets AUTODL_HOME to %LOCALAPPDATA%\Auto-Downloader.
HOME = Path(os.environ.get("AUTODL_HOME", REPO_ROOT))

# Single setting for where downloaded files live. Override with AUTODL_ROOT (set by the desktop shell/tests).
DOWNLOADS_ROOT = Path(os.environ.get("AUTODL_ROOT", r"D:\Auto-Downloads"))
QUARANTINE_DIR = DOWNLOADS_ROOT / "quarantine"
LIBRARY_DIR = DOWNLOADS_ROOT / "library"
REVIEW_DIR = DOWNLOADS_ROOT / "review"

# Keep the Playwright browser inside the repo folder (self-contained).
os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(HOME / "runtime" / "browsers"))

# Extensions the harness will accept. Anything else is refused (no documents or executables).
ALLOWED_EXTENSIONS = {".iso", ".img", ".bin", ".csv", ".gz", ".xz", ".zst", ".bz2", ".zip", ".tar", ".txt"}

# Checksum/side files fetched as text, never kept as library items.
CHECKSUM_SUFFIXES = (".sha256", ".sha256sum", ".sha512", ".md5")

MAX_PAGE_LINKS = 60          # numbered links shown per page view
DOWNLOAD_TIMEOUT_S = 6 * 3600  # per-file ceiling

for d in (QUARANTINE_DIR, LIBRARY_DIR, REVIEW_DIR):
    d.mkdir(parents=True, exist_ok=True)
