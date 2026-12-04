"""Web front end: one FastAPI service, one HTML page. Bound to localhost only."""
import hmac
import os
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel

from . import settings
from . import worker as W
from .store import Store

store = Store()
worker = W.Worker(store)
app = FastAPI(title="Auto-Downloader")
HERE = Path(__file__).parent
ALLOWED_HOSTS = {"127.0.0.1", "localhost"}
BUILD = time.strftime("%Y-%m-%d %H:%M", time.localtime(max(p.stat().st_mtime for p in HERE.glob("*.py"))))  # newest code file
TOKEN = os.environ.get("AUTODL_TOKEN", "")  # set by the desktop shell; empty when run by hand with run.ps1


@app.middleware("http")
async def guard(request: Request, call_next):
    """The service is local-only. Refuse foreign Host headers (DNS rebinding) and cross-site writes (CSRF)."""
    host = (request.headers.get("host") or "").rsplit(":", 1)[0].strip("[]")
    if host not in ALLOWED_HOSTS:
        return JSONResponse({"error": "bad host"}, status_code=403)
    if request.method != "GET" and request.headers.get("x-autodl") != "1":
        return JSONResponse({"error": "missing X-AutoDL header"}, status_code=403)
    if TOKEN and request.url.path != "/health":
        # Desktop shell: a per-launch secret. The shell opens /?token=..., we trade it for a strict cookie.
        if request.method == "GET" and hmac.compare_digest(request.query_params.get("token", ""), TOKEN):
            resp = RedirectResponse(request.url.path, status_code=303)
            resp.set_cookie("autodl", TOKEN, httponly=True, samesite="strict")
            return resp
        if not hmac.compare_digest(request.cookies.get("autodl", ""), TOKEN):
            return JSONResponse({"error": "not authorised"}, status_code=403)
    return await call_next(request)


@app.on_event("startup")
def start_worker():
    if not worker.is_alive():
        worker.start()


class ProfileIn(BaseModel):
    name: str
    domains: list[str]


class SettingsIn(BaseModel):
    downloads_root: str | None = None
    max_download_gb: float | None = None
    stall_minutes: float | None = None


class JobsIn(BaseModel):
    profile_id: int
    text: str


def _wrap(fn, *a):
    try:
        return fn(*a)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/")
def index():
    return FileResponse(HERE / "index.html")


@app.get("/api/state")
def state():
    jobs = store.jobs()
    for j in jobs:  # keep the list light; details come from /api/jobs/{id}
        j["detail"] = {"model_seconds": j["detail"].get("model_seconds")}
    return {"build": BUILD, "profiles": store.profiles(), "jobs": jobs, "counts": store.counts(),
            "worker": {"paused": worker.paused.is_set(), "current": worker.current, "last_error": worker.last_error,
                       "model": W.MODEL_FILE, "model_running": worker.llm is not None}}


@app.get("/api/settings")
def get_settings():
    from . import config
    return {**settings.load(), "active_downloads_root": str(config.DOWNLOADS_ROOT)}


@app.post("/api/settings")
def set_settings(s: SettingsIn):
    from . import config
    saved = _wrap(settings.save, s.model_dump(exclude_none=True))
    return {**saved, "active_downloads_root": str(config.DOWNLOADS_ROOT),
            "restart_needed": bool(saved["downloads_root"]) and Path(saved["downloads_root"]) != config.DOWNLOADS_ROOT}


@app.get("/api/jobs/{jid}")
def job_detail(jid: int):
    j = store.job(jid)
    if not j:
        raise HTTPException(404)
    return j


@app.post("/api/profiles")
def add_profile(p: ProfileIn):
    try:
        return {"id": store.add_profile(p.name, p.domains)}
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # duplicate name etc.
        raise HTTPException(400, str(e))


@app.delete("/api/profiles/{pid}")
def del_profile(pid: int):
    _wrap(store.delete_profile, pid)
    return {"ok": True}


@app.post("/api/jobs")
def add_jobs(j: JobsIn):
    if not store.profile(j.profile_id):
        raise HTTPException(400, "unknown profile")
    return {"added": _wrap(store.add_jobs, j.profile_id, j.text)}


@app.post("/api/jobs/{jid}/{action}")
def job_action(jid: int, action: str):
    fn = {"accept": W.accept, "retry": W.retry, "discard": W.discard}.get(action)
    if not fn:
        raise HTTPException(404)
    _wrap(fn, store, jid)
    return {"ok": True}


@app.post("/api/worker/{what}")
def worker_ctl(what: str):
    if what == "pause":
        worker.paused.set()
    elif what == "resume":
        worker.paused.clear()
    else:
        raise HTTPException(404)
    return {"paused": worker.paused.is_set()}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("AUTODL_PORT", "8800")), log_level="warning")
