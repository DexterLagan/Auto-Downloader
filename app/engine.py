"""Runs the local model on the best hardware that actually works.

  * The model catalogue (what can be chosen, where its files are, how to fetch them).
  * The llama.cpp builds: the CPU build installed at first run, plus pinned GPU builds fetched when a GPU is found.
  * The launch plan: CUDA or Vulkan when a usable graphics card is detected, always ending at the CPU. A build that
    cannot see the card, fails to load the model, or crashes while answering is dropped for the rest of the session."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from . import hardware, settings
from .config import HOME
from .llm import MODELS_DIR, SERVER_EXE, LlamaServer

RUNTIME = HOME / "runtime"
BUILDS = json.loads((Path(__file__).with_name("llama_builds.json")).read_text(encoding="utf-8"))
NO_WINDOW = 0x08000000
_SWIFT = "https://huggingface.co/ukisai/Swift-Qwen4-35B-A3B-GGUF/resolve/main/Q4_K_M/"

MODELS = {
    "gemma-e4b": {
        "label": "Gemma 4 E4B (5 GB, the default)", "new_llama": False, "moe": False, "weights_gb": 5.0, "need_gb": 8,
        "files": [{"name": os.environ.get("AUTODL_MODEL", "gemma-4-E4B-it-Q4_K_M.gguf"), "size": None}],  # fetched at first run
    },
    "swift-qwen4": {
        "label": "Swift Qwen4 35B-A3B (35 GB, needs a big PC)", "new_llama": True, "moe": True, "weights_gb": 23.7, "need_gb": 32,
        # the second file is Qwen4's per-layer embedding table: llama.cpp reads it from disk as needed (--ple)
        "files": [
            {"name": "Swift-Qwen4-35B-A3B-Q4_K_M-00001-of-00002.gguf", "size": 23664328672, "url": _SWIFT,
             "sha256": "0ff258f1acaa79f95d713c1e2b9fdb20bbe8d149ec5928cb4d30a5882916961a"},
            {"name": "Swift-Qwen4-35B-A3B-Q4_K_M-00002-of-00002.gguf", "size": 11520258240, "url": _SWIFT, "ple": True,
             "sha256": "419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4"},
        ],
    },
}
DEFAULT_MODEL = "gemma-e4b"

failed: dict[str, str] = {}   # backend -> why it was dropped (this session only)
status = {"backend": "", "note": ""}            # what the running model uses, and what the page should know
progress = {"what": "", "done": 0, "total": 0, "error": "", "busy": False}
_download_lock = threading.Lock()  # one model download at a time
_build_lock = threading.Lock()     # llama.cpp builds: must not wait behind a model download
_cancel = threading.Event()


# --- downloads ----------------------------------------------------------------------------------
def fetch(url: str, dest: Path, size: int, sha256: str, what: str, cancel: threading.Event | None = None):
    """Download with resume into dest, then check size and sha256. Progress is visible to the page."""
    if dest.exists() and dest.stat().st_size == size and _sha256(dest) == sha256:
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    for attempt in range(6):
        have = part.stat().st_size if part.exists() else 0
        if have >= size:
            break
        req = urllib.request.Request(url, headers={"Range": f"bytes={have}-"} if have else {})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                if have and r.status != 206:
                    have = 0
                with open(part, "ab" if have else "wb") as f:
                    while chunk := r.read(1 << 20):
                        if cancel and cancel.is_set():
                            raise RuntimeError("download cancelled")
                        f.write(chunk)
                        have += len(chunk)
                        progress.update(what=what, done=have, total=size)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if attempt == 5:
                raise RuntimeError(f"cannot download {what}: {e}") from None
            time.sleep(3 * (attempt + 1))
    progress.update(what=f"checking {what}", done=0, total=0)
    if part.stat().st_size != size or _sha256(part) != sha256:
        part.unlink()
        raise RuntimeError(f"{what}: size or checksum mismatch, the file was deleted")
    part.replace(dest)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 22):
            h.update(chunk)
    return h.hexdigest()


def ensure_build(backend: str) -> Path:
    """The llama-server.exe of a pinned build, fetched and unpacked if it is not there yet."""
    final = RUNTIME / "llama" / f"{BUILDS['tag']}-{backend}"
    exe = final / "llama-server.exe"
    if exe.exists():
        return exe
    with _build_lock:
        if exe.exists():
            return exe
        progress.update(busy=True, error="")
        try:
            tmp = final.with_name(final.name + ".new")
            shutil.rmtree(tmp, ignore_errors=True)
            for a in BUILDS["builds"][backend]:
                z = RUNTIME / "downloads" / a["name"]
                status["note"] = f"getting llama.cpp for {backend}"
                fetch(BUILDS["base"] + a["name"], z, a["size"], a["sha256"], f"llama.cpp ({backend})")
                with zipfile.ZipFile(z) as zf:
                    zf.extractall(tmp)
                z.unlink()
            found = next(tmp.rglob("llama-server.exe"), None)
            if found is None:
                raise RuntimeError("the llama.cpp archive holds no llama-server.exe")
            shutil.rmtree(final, ignore_errors=True)
            final.parent.mkdir(parents=True, exist_ok=True)
            found.parent.rename(final)
            shutil.rmtree(tmp, ignore_errors=True)
        finally:
            progress.update(busy=False, what="", done=0, total=0)
            status["note"] = ""
    return exe


# --- models -------------------------------------------------------------------------------------
def find_file(spec: dict) -> Path | None:
    """A model file in the app's models folder, or in the extra folder from the settings (or one level below it)."""
    extra = settings.load()["models_dir"]
    dirs = [MODELS_DIR]
    if extra and Path(extra).is_dir():
        dirs += [Path(extra)] + sorted(p for p in Path(extra).iterdir() if p.is_dir())
    for d in dirs:
        p = d / spec["name"]
        if p.is_file() and (spec["size"] is None or p.stat().st_size == spec["size"]):
            return p
    return None


def model_id() -> str:
    mid = settings.load()["local_model"]
    return mid if mid in MODELS else DEFAULT_MODEL


def catalogue() -> list[dict]:
    ram = hardware.detect()["ram_gb"]
    vram = max((g["vram_gb"] for g in hardware.detect()["gpus"] if hardware.usable(g)), default=0)
    out = []
    for mid, m in MODELS.items():
        warn = ""
        if ram + vram < m["need_gb"] * 0.95:
            warn = (f"This PC has {ram:g} GB of memory" + (f" and {vram:g} GB on the graphics card" if vram else "")
                    + f"; this model wants about {m['need_gb']} GB and would be very slow or fail to load.")
        out.append({"id": mid, "label": m["label"], "installed": all(find_file(f) for f in m["files"]),
                    "can_download": all("url" in f for f in m["files"]), "warning": warn,
                    "size_gb": round(sum(f["size"] or 0 for f in m["files"]) / 1e9, 1) or m["weights_gb"]})
    return out


def download_model(mid: str):
    """Fetch a catalogue model into the app's models folder, in the background."""
    m = MODELS.get(mid)
    if not m or not all("url" in f for f in m["files"]):
        raise ValueError("That model cannot be downloaded from here.")
    missing = [f for f in m["files"] if not find_file(f)]
    if not missing:
        return
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    need = sum(f["size"] for f in missing)
    if shutil.disk_usage(MODELS_DIR).free < need + 2e9:
        raise ValueError(f"Not enough free disk space: this model needs {need / 1e9:.0f} GB.")
    if not _download_lock.acquire(blocking=False):
        raise ValueError("Another download is already running.")
    _cancel.clear()
    progress.update(busy=True, error="", what=m["label"], done=0, total=need)

    def run():
        try:
            for f in missing:
                fetch(f["url"] + f["name"], MODELS_DIR / f["name"], f["size"], f["sha256"], f["name"], _cancel)
        except Exception as e:
            progress["error"] = str(e)
        finally:
            progress.update(busy=False, what="", done=0, total=0)
            _download_lock.release()

    threading.Thread(target=run, daemon=True, name="model-download").start()


def cancel_download():
    _cancel.set()


# --- the launch plan ----------------------------------------------------------------------------
def backends(mode: str, hw: dict) -> list[tuple[str, dict | None]]:
    """[(backend, graphics card)] to try in order; the CPU is always last."""
    plan = []
    gpu = next((g for g in hw["gpus"] if hardware.usable(g)), None)
    if gpu is None and mode == "gpu" and hw["gpus"]:
        gpu = hw["gpus"][0]  # the user insists: try whatever adapter there is
    if gpu and mode != "cpu":
        if gpu["vendor"] == "nvidia" and gpu.get("driver"):
            major = int(re.match(r"\d+", gpu["driver"]).group(0))
            if major >= 580:
                plan.append(("cuda-13.5", gpu))
            elif major >= 551:
                plan.append(("cuda-12.4", gpu))
        plan.append(("vulkan", gpu))
    plan.append(("cpu", None))
    return [(b, g) for b, g in plan if b == "cpu" or b not in failed]


def devices(exe: Path) -> list[tuple[str, str, int]]:
    """[(device id, name, memory MiB)] that this build can really use."""
    r = subprocess.run([str(exe), "--list-devices"], capture_output=True, text=True, timeout=120, creationflags=NO_WINDOW)
    found = re.findall(r"^\s*((?:CUDA|Vulkan)\d+):\s*(.+?)\s*\((\d+) MiB", r.stdout + r.stderr, re.M)
    return [(i, n, int(m)) for i, n, m in found]


def extra_args(m: dict, backend: str, gpu: dict | None, seen: list) -> list[list[str]]:
    """Argument sets to try for one backend, most ambitious first."""
    ple = []
    for f in m["files"]:
        if f.get("ple"):
            ple += ["--ple", str(find_file(f))]
    if backend == "cpu":
        return [ple]
    base = list(ple)
    if backend == "vulkan":  # one card only: splitting with integrated graphics slows everything down
        base += ["--device", max(seen, key=lambda d: d[2])[0]]
    vram_mib = max(d[2] for d in seen)
    if not m["moe"] or vram_mib >= (m["weights_gb"] + 4) * 1024:
        return [base]  # llama.cpp's --fit puts as many layers on the card as its memory allows
    cache = max(1500, min(vram_mib // 2, 12000))  # MoE: experts stay in RAM, the busy ones are cached on the card
    return [base + ["-cmoe", "--moe-cache-mib", str(cache)], base + ["-cmoe", "--moe-cache-mib", str(cache // 2)]]


class LocalModel:
    """The chosen local model behind the same start / stop / chat_json interface as the other clients."""

    def __init__(self, mid: str | None = None, mode: str | None = None):
        self.mid = mid or model_id()
        self.mode = mode or settings.load()["compute"]
        self.server: LlamaServer | None = None
        self.backend = ""

    def start(self):
        m = MODELS[self.mid]
        paths = [find_file(f) for f in m["files"]]
        if not all(paths):
            raise RuntimeError(f"The files of {m['label']} are not there yet: download it in Settings, or pick another model.")
        timeout = 1200 if m["weights_gb"] > 10 else 300
        errors = []
        for backend, gpu in backends(self.mode, hardware.detect()):
            try:
                if backend == "cpu":
                    exe = ensure_build("cpu") if m["new_llama"] or not SERVER_EXE.exists() else SERVER_EXE
                    seen = []
                else:
                    exe = ensure_build(backend)
                    seen = devices(exe)
                    if not seen:
                        raise RuntimeError("llama.cpp found no usable graphics device")
                for args in extra_args(m, backend, gpu, seen):
                    server = LlamaServer(paths[0], exe=exe, extra_args=args)
                    try:
                        status["note"] = f"loading on {backend}"
                        server.start(timeout)
                    except Exception as e:
                        server.stop()
                        errors.append(f"{backend}: {e}")
                        continue
                    self.server, self.backend = server, backend
                    why = "; ".join(f"{b} did not work ({w})" for b, w in failed.items())
                    status.update(backend=backend, note=why[:300])
                    return self
                raise RuntimeError(errors[-1] if errors else "did not start")
            except Exception as e:
                if backend == "cpu":
                    status.update(backend="", note="")
                    raise
                failed[backend] = str(e)[:150]
        raise RuntimeError("; ".join(errors) or "the local model did not start")

    def stop(self):
        if self.server:
            self.server.stop()
            self.server = None
        status.update(backend="", note="")

    def chat_json(self, system: str, user: str, schema: dict, max_tokens=120) -> dict:
        try:
            return self.server.chat_json(system, user, schema, max_tokens)
        except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
            died = self.server.proc is None or self.server.proc.poll() is not None
            crashed = died or (isinstance(e, urllib.error.HTTPError) and e.code >= 500)
            if self.backend == "cpu" or not crashed:
                raise
            failed[self.backend] = f"it failed while answering: {e}"[:150]
            self.stop()
            self.start()
            return self.server.chat_json(system, user, schema, max_tokens)

    def __enter__(self):
        return self.start()

    def __exit__(self, *a):
        self.stop()


def reset():
    """After a settings change: give every backend another chance."""
    failed.clear()
