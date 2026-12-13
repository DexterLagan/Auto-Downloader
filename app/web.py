"""Web front end: one FastAPI service, one HTML page. Bound to localhost only."""
import hmac
import os
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel

from . import engine, hardware, settings
from . import research as R
from . import worker as W
from .store import Store

store = Store()
worker = W.Worker(store)
research = R.Research(store, worker)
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
    search_minutes: float | None = None
    pause_seconds: float | None = None
    llm_provider: str | None = None
    openrouter_model: str | None = None
    local_model: str | None = None
    compute: str | None = None
    models_dir: str | None = None


class KeyIn(BaseModel):
    key: str


class ChatIn(BaseModel):
    text: str


class ItemIn(BaseModel):
    name: str | None = None
    url: str | None = None
    note: str | None = None
    checked: bool | None = None


class JobsIn(BaseModel):
    profile_id: int
    text: str
    save: str = ""   # '' = download files; 'pdf', 'html' or 'both' = save the pages at these addresses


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
    return {"build": BUILD, "profiles": store.profiles(), "recipes": store.recipes(), "jobs": jobs, "counts": store.counts(),
            "worker": {"paused": worker.paused.is_set(), "current": worker.current,
                       "waiting": worker.waiting_note(), "last_error": worker.last_error,
                       "model": worker.model_label()[0], "model_local": worker.model_label()[1],
                       "model_running": worker.llm is not None, "model_backend": engine.status["backend"],
                       "model_note": engine.status["note"], "download": engine.progress}}


@app.get("/api/live")
def live_meta():
    from .fetcher import LIVE
    return {"seq": LIVE["seq"], "url": LIVE["url"], "title": LIVE["title"], "note": LIVE["note"],
            "age": round(time.time() - LIVE["t"]) if LIVE["t"] else None, "has_image": bool(LIVE["jpg"]),
            "log": LIVE["log"], "job": worker.current}


@app.get("/api/live.jpg")
def live_image():
    from fastapi.responses import Response
    from .fetcher import LIVE
    if not LIVE["jpg"]:
        raise HTTPException(404)
    return Response(LIVE["jpg"], media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.get("/api/settings")
def get_settings():
    from . import config
    from .llm import openrouter_key
    # the key itself is never sent to the page, only whether there is one
    return {**settings.load(), "active_downloads_root": str(config.DOWNLOADS_ROOT), "openrouter_key_set": bool(openrouter_key())}


@app.get("/api/hardware")
def get_hardware():
    hw = hardware.detect(refresh=True)
    cfg = settings.load()
    return {**hw, "gpus": [{**g, "usable": hardware.usable(g)} for g in hw["gpus"]],
            "plan": [b for b, _ in engine.backends(cfg["compute"], hw)], "models": engine.catalogue(), "download": engine.progress}


@app.post("/api/models/{mid}/download")
def download_model(mid: str):
    _wrap(engine.download_model, mid)
    return {"ok": True}


@app.post("/api/models/cancel")
def cancel_model_download():
    engine.cancel_download()
    return {"ok": True}


@app.post("/api/openrouter/key")
def set_openrouter_key(k: KeyIn):
    from .llm import save_openrouter_key
    _wrap(save_openrouter_key, k.key)
    return {"openrouter_key_set": True}


@app.get("/api/openrouter/models")
def openrouter_models():
    from .llm import openrouter_models as listing
    try:
        return {"models": listing()}
    except Exception as e:
        raise HTTPException(502, f"could not load the OpenRouter model list: {e}")


@app.post("/api/settings")
def set_settings(s: SettingsIn):
    from . import config
    saved = _wrap(settings.save, s.model_dump(exclude_none=True))
    engine.reset()  # a changed setting gives the graphics card another chance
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


@app.put("/api/profiles/{pid}")
def edit_profile(pid: int, p: ProfileIn):
    _wrap(store.update_profile, pid, p.name, p.domains)
    return {"ok": True}


class RecipeIn(BaseModel):
    search_url: str = ""
    query: str = ""
    file_url: str = ""


@app.post("/api/recipes")
def add_recipe(r: RecipeIn):
    return {"domain": _wrap(store.add_recipe, r.search_url, r.query, r.file_url)}


@app.delete("/api/recipes/{domain}")
def del_recipe(domain: str):
    store.delete_recipe(domain)
    return {"ok": True}


@app.post("/api/jobs/{jid}/teach")
def teach_from_job(jid: int):
    """Learn from a job that found the right file: remember its site's search address and file location."""
    import ast
    import re
    j = store.job(jid)
    if not j or not j["chosen_url"]:
        raise HTTPException(400, "this job did not pick a file, so there is nothing to learn from")
    search_url = query = ""
    for s in j["detail"].get("steps", []):
        m = re.match(r"site search for (.+): ok$", s.get("note", ""))
        if m and s.get("page_url"):
            try:
                search_url, query = s["page_url"], ast.literal_eval(m.group(1))
            except Exception:
                pass
    try:
        domain = store.add_recipe(search_url, query, j["chosen_url"])
    except ValueError:  # the query is not in the results address (a form post, say): keep just the file location
        domain = store.add_recipe("", "", j["chosen_url"])
    return {"domain": domain}


@app.delete("/api/profiles/{pid}")
def del_profile(pid: int):
    _wrap(store.delete_profile, pid)
    return {"ok": True}


@app.post("/api/jobs")
def add_jobs(j: JobsIn):
    if not store.profile(j.profile_id):
        raise HTTPException(400, "unknown profile")
    return {"added": _wrap(store.add_jobs, j.profile_id, j.text, j.save)}


@app.get("/api/research")
def research_state():
    return research.state()


@app.post("/api/research/message")
def research_message(m: ChatIn):
    _wrap(research.send, m.text)
    return {"ok": True}


@app.post("/api/research/stop")
def research_stop():
    research.stop()
    return {"ok": True}


@app.post("/api/research/reset")
def research_reset(chat_only: bool = False):
    _wrap(lambda: research.reset(chat_only))
    return {"ok": True}


@app.post("/api/research/items")
def research_add_item(i: ItemIn):
    return _wrap(research.add_item, i.name or "", i.url or "", i.note or "")


@app.put("/api/research/items/{iid}")
def research_update_item(iid: int, i: ItemIn):
    _wrap(lambda: research.update_item(iid, **i.model_dump(exclude_none=True)))
    return {"ok": True}


@app.delete("/api/research/items/{iid}")
def research_delete_item(iid: int):
    research.delete_item(iid)
    return {"ok": True}


@app.post("/api/research/select/{what}")
def research_select(what: str):
    if what not in ("all", "none"):
        raise HTTPException(404)
    research.set_all(what == "all")
    return {"ok": True}


@app.post("/api/research/launch")
def research_launch(save: str = ""):
    return {"queued": _wrap(research.launch, save)}


@app.post("/api/queue/clear")
def clear_queue():
    return {"cleared": _wrap(W.clear_queue, store)}


@app.post("/api/jobs/clear-discarded")
def clear_discarded():
    return {"removed": _wrap(store.delete_discarded)}


@app.post("/api/review/discard-all")
def discard_all_review():
    return {"discarded": _wrap(W.discard_all_review, store)}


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
