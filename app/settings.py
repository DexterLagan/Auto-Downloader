"""User settings, kept in data\\settings.json. Read fresh each time so most changes apply to the next job."""
import json
import os
import re
from pathlib import Path

HOME = Path(os.environ.get("AUTODL_HOME", Path(__file__).resolve().parent.parent))
PATH = HOME / "data" / "settings.json"

DEFAULTS = {
    "downloads_root": "",      # empty = default (D:\Auto-Downloads if there is a D: drive, else Downloads\Auto-Downloads)
    "max_download_gb": 40.0,   # a file bigger than this is cancelled
    "stall_minutes": 3.0,      # a download that receives no data for this long is cancelled
    "search_minutes": 30.0,    # how long one title may keep searching (retries, other search words, other sites)
    "pause_seconds": 60.0,     # wait between one search or job and the next (sites that allow one download per IP)
    "llm_provider": "local",   # "local" = Gemma on this PC; "openrouter" = a model on OpenRouter (page text leaves the PC)
    "openrouter_model": "google/gemma-4-26b-a4b-it",
    "local_model": "gemma-e4b",  # which model runs on this PC (see engine.MODELS)
    "compute": "auto",          # "auto" = graphics card if a usable one is found, "cpu", or "gpu" = try any adapter
    "models_dir": "",           # an extra folder that already holds model files
}


def load() -> dict:
    out = dict(DEFAULTS)
    try:
        data = json.loads(PATH.read_text(encoding="utf-8"))
        for k in DEFAULTS:
            if k in data and isinstance(data[k], type(DEFAULTS[k])) or (k in data and isinstance(DEFAULTS[k], float) and isinstance(data[k], int)):
                out[k] = data[k]
    except (OSError, ValueError):
        pass
    if out["llm_provider"] == "openrouter":  # without a key the cloud model cannot work: stay on the local one
        from .llm import openrouter_key
        if not openrouter_key():
            out["llm_provider"] = "local"
    return out


def validate(new: dict) -> dict:
    """Return a clean settings dict or raise ValueError with a message for the user."""
    cur = load()
    root = str(new.get("downloads_root", cur["downloads_root"]) or "").strip()
    if root:
        p = Path(root)
        if not p.is_absolute() or root.startswith("\\\\"):
            raise ValueError("The downloads folder must be a full local path such as D:\\Auto-Downloads.")
        try:
            p.mkdir(parents=True, exist_ok=True)
            probe = p / ".write-test"
            probe.write_text("x")
            probe.unlink()
        except OSError as e:
            raise ValueError(f"Cannot write to that folder: {e}")
    try:
        gb = float(new.get("max_download_gb", cur["max_download_gb"]))
        minutes = float(new.get("stall_minutes", cur["stall_minutes"]))
        search = float(new.get("search_minutes", cur["search_minutes"]))
        pause = float(new.get("pause_seconds", cur["pause_seconds"]))
    except (TypeError, ValueError):
        raise ValueError("Limits must be numbers.")
    if not 1 <= search <= 600:
        raise ValueError("Search time per title must be between 1 and 600 minutes.")
    if not 0 <= pause <= 3600:
        raise ValueError("Pause between searches must be between 0 and 3600 seconds.")
    if not 0.1 <= gb <= 2000:
        raise ValueError("Largest download must be between 0.1 and 2000 GB.")
    if not 0.5 <= minutes <= 120:
        raise ValueError("Stall timeout must be between 0.5 and 120 minutes.")
    provider = str(new.get("llm_provider", cur["llm_provider"]))
    model = str(new.get("openrouter_model", cur["openrouter_model"]) or "").strip()
    if provider not in ("local", "openrouter"):
        raise ValueError("The model must be 'local' or 'openrouter'.")
    if not re.fullmatch(r"[\w.\-:/~]{3,100}", model):
        raise ValueError("Pick an OpenRouter model, for example google/gemma-4-26b-a4b-it.")
    if provider == "openrouter":
        from .llm import openrouter_key
        if not openrouter_key():
            raise ValueError("Add your OpenRouter key first (Save key), then choose OpenRouter.")
    local_model = str(new.get("local_model", cur["local_model"]))
    compute = str(new.get("compute", cur["compute"]))
    models_dir = str(new.get("models_dir", cur["models_dir"]) or "").strip()
    from .engine import MODELS
    if local_model not in MODELS:
        raise ValueError("Unknown local model.")
    if compute not in ("auto", "cpu", "gpu"):
        raise ValueError("The model can run on 'auto', 'cpu' or 'gpu'.")
    if models_dir and (not Path(models_dir).is_dir() or models_dir.startswith("\\\\")):
        raise ValueError("The extra model folder must be an existing local folder.")
    return {"local_model": local_model, "compute": compute, "models_dir": models_dir, "downloads_root": root, "max_download_gb": gb, "stall_minutes": minutes,
            "search_minutes": search, "pause_seconds": pause, "llm_provider": provider, "openrouter_model": model}


def save(new: dict) -> dict:
    clean = validate(new)
    PATH.parent.mkdir(parents=True, exist_ok=True)
    PATH.write_text(json.dumps(clean, indent=2), encoding="utf-8")
    return clean
