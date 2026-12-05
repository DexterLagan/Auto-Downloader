"""Background worker: one job at a time. Search with the model, download, verify, file the result."""
import os
import shutil
import threading
import time
import traceback
from pathlib import Path
from urllib.parse import urlparse

from . import config
from .chooser import Outcome, find_file
from .fetcher import DownloadAborted, NotAFile, Session, finish, live_log
from .llm import LlamaServer
from .store import Store

MODEL_FILE = os.environ.get("AUTODL_MODEL", "gemma-4-E4B-it-Q4_K_M.gguf")
IDLE_STOP_S = 600  # stop llama-server after 10 idle minutes to give the RAM back


class Worker(threading.Thread):
    def __init__(self, store: Store):
        super().__init__(daemon=True, name="worker")
        self.store = store
        self.paused = threading.Event()
        self.stop_flag = threading.Event()
        self.llm: LlamaServer | None = None
        self.current: int | None = None
        self.last_error = ""

    def _ensure_llm(self):
        if self.llm is None:
            self.llm = LlamaServer(MODEL_FILE).start()
        return self.llm

    def _stop_llm(self):
        if self.llm:
            self.llm.stop()
            self.llm = None

    def run(self):
        idle_since = time.time()
        while not self.stop_flag.is_set():
            job = None if self.paused.is_set() else self.store.next_queued()
            if not job:
                if self.llm and time.time() - idle_since > IDLE_STOP_S:
                    self._stop_llm()
                time.sleep(2)
                continue
            self.current = job["id"]
            try:
                self.process(job)
            except Exception as e:  # never let one job kill the worker; park it for a human
                self.last_error = repr(e)
                self.store.update(job["id"], status="needs_review", reason=f"worker error: {e!r}"[:300],
                                  detail={"traceback": traceback.format_exc()[-2000:]})
            self.current = None
            idle_since = time.time()
        self._stop_llm()

    def process(self, job: dict):
        st = self.store
        profile = st.profile(job["profile_id"])
        jid = job["id"]
        anysite = profile["domains"] == ["*"]
        recipes = st.recipes()
        start =job["hint_url"] or ("https://www.bing.com/" if anysite else f"https://{profile['domains'][0]}/")
        st.update(jid, status="searching", reason="", attempts=job["attempts"] + 1)
        live_log(f"job #{jid}: {job['title']}")
        sess = Session(profile["domains"])
        try:
            if not sess.allow.check(start)[0]:
                st.update(jid, status="needs_review", reason=f"hint URL is outside the source profile: {start}")
                return
            if job["hint_url"]:
                out = find_file(self._ensure_llm(), sess, job["title"], start, recipes=recipes)
            elif anysite:  # no site limit and no start page: begin from web search results
                out = find_file(self._ensure_llm(), sess, job["title"], start, web=True, recipes=recipes)
            else:  # no start page: search each allowed site in turn with its own search box
                notes = []
                for dom in profile["domains"]:
                    try:
                        out = find_file(self._ensure_llm(), sess, job["title"], f"https://{dom}/", search=True, recipes=recipes)
                    except Exception as e:  # one dead site must not stop the others
                        out = Outcome("give_up", steps=[{"url": dom, "note": f"site failed: {str(e)[:120]}"}])
                    notes += out.steps
                    if out.result == "download":
                        break
                out.steps = notes
            detail = {"steps": out.steps, "model_seconds": round(out.seconds, 1)}
            if out.result != "download" or out.link is None:
                why = out.steps[-1].get("decision", {}).get("reason") if out.steps and "decision" in out.steps[-1] \
                    else (out.steps[-1].get("note") if out.steps else "no steps")
                st.update(jid, status="needs_review", reason=f"model found no matching link: {why}", detail=detail)
                return
            st.update(jid, status="downloading", chosen_url=out.link.href, detail=detail)
            try:
                quarantined = sess.download(out.link, max_bytes=job["max_mb"] * 1.05e6 if job["max_mb"] else None)
            except (DownloadAborted, NotAFile) as e:
                st.update(jid, status="needs_review", reason=str(e)[:300], detail=detail)
                return
            st.update(jid, status="verifying")
            siblings = sess.links() if sess.page.url else []
            rec = finish(sess, title=job["title"], link=out.link, quarantined=quarantined, siblings=siblings,
                         min_mb=job["min_mb"], max_mb=job["max_mb"], override_sha256=job["sha256"], force_review=anysite)
            detail["record"] = rec
            st.update(jid, status="verified" if rec["outcome"] == "verified" else "needs_review",
                      reason=rec["reason"], file_path=rec["file"], detail=detail)
        finally:
            sess.close()


# --- human actions on the review queue ---------------------------------------------------------
def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def accept(store: Store, jid: int):
    """A person looked at the file and accepts it: move it from review to the library."""
    job = store.job(jid)
    if not job or job["status"] != "needs_review" or not job["file_path"]:
        raise ValueError("job has no file waiting in the review queue")
    src = Path(job["file_path"])
    if not _inside(src, config.REVIEW_DIR) or not src.exists():
        raise ValueError("file is not in the review folder")
    dst = config.LIBRARY_DIR / src.name
    shutil.move(str(src), dst)
    meta = src.with_suffix(src.suffix + ".json")
    if meta.exists():
        shutil.move(str(meta), dst.with_suffix(dst.suffix + ".json"))
    store.update(jid, status="verified", file_path=str(dst), reason=f"accepted by hand (was: {job['reason']})"[:300])


def _drop_review_file(job):
    if job["file_path"]:
        p = Path(job["file_path"])
        if _inside(p, config.REVIEW_DIR):
            for f in (p, p.with_suffix(p.suffix + ".json")):
                f.unlink(missing_ok=True)


def retry(store: Store, jid: int):
    job = store.job(jid)
    if not job or job["status"] not in ("needs_review", "discarded"):
        raise ValueError("only review or discarded jobs can be retried")
    _drop_review_file(job)
    store.update(jid, status="queued", reason="retry", file_path=None, chosen_url=None)


def discard(store: Store, jid: int):
    job = store.job(jid)
    if not job or job["status"] != "needs_review":
        raise ValueError("only review jobs can be discarded")
    _drop_review_file(job)
    store.update(jid, status="discarded", reason=f"discarded by hand (was: {job['reason']})"[:300], file_path=None)

