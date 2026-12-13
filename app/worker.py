"""Background worker: one job at a time. Search with the model, download, verify, file the result.

Politeness rules (some sites allow one download per IP and block the next until the first finishes):
  * only one job, and so one download, runs at a time;
  * a pause (default 60 s) separates one job from the next, and one search from the next inside a job;
  * a title may keep trying (other search words, other sites, retries) for up to the search time (default 30 min)."""
import os
import shutil
import threading
import time
import traceback
from pathlib import Path

from . import config, engine, settings
from .chooser import core_words, find_file, plan_queries
from .fetcher import DownloadAborted, NotAFile, Session, finish, live_log
from .llm import OpenRouterClient
from .pagesave import save_job as save_page
from .store import Store

IDLE_STOP_S = 600  # stop llama-server after 10 idle minutes to give the RAM back
MAX_PLANS = 3      # the first search plan, then up to two fresh ones that avoid the words already tried


class Worker(threading.Thread):
    def __init__(self, store: Store):
        super().__init__(daemon=True, name="worker")
        self.store = store
        self.paused = threading.Event()
        self.stop_flag = threading.Event()
        self.llm: engine.LocalModel | OpenRouterClient | None = None
        self.llm_kind: tuple | None = None
        self.llm_lock = threading.Lock()
        self.current: int | None = None
        self.last_error = ""
        self.cooldown_until = 0.0       # no new job starts before this time
        self.wait_until = 0.0           # shown in the page: what the worker is waiting for
        self.wait_why = ""

    def waiting_note(self):
        left = self.wait_until - time.time()
        return {"why": self.wait_why, "seconds": round(left)} if left > 0 else None

    def model_label(self) -> tuple[str, bool]:
        """(what the page shows as the model, whether it runs on this PC)."""
        cfg = settings.load()
        return (f"OpenRouter: {cfg['openrouter_model']}", False) if cfg["llm_provider"] == "openrouter" else (engine.MODELS[engine.model_id()]["files"][0]["name"], True)

    def _ensure_llm(self):
        with self.llm_lock:  # the research chat and the worker may both ask at once
            cfg = settings.load()
            want = ("openrouter", cfg["openrouter_model"]) if cfg["llm_provider"] == "openrouter" else ("local", engine.model_id(), cfg["compute"], cfg["models_dir"])
            if self.llm is not None and self.llm_kind != want:  # the setting changed: drop the old model, load the new one
                self._stop_llm()
            if self.llm is None:
                self.llm = (OpenRouterClient(want[1]) if want[0] == "openrouter" else engine.LocalModel()).start()
                self.llm_kind = want
            return self.llm

    def _stop_llm(self):
        if self.llm:
            self.llm.stop()
            self.llm = None

    def _wait(self, seconds: float, why: str, deadline: float | None = None) -> bool:
        """Sleep in short steps. False if the app is stopping or the time budget would run out first."""
        end = time.time() + seconds
        if deadline is not None and end >= deadline:
            return False
        self.wait_until, self.wait_why = end, why
        while time.time() < end:
            if self.stop_flag.is_set():
                self.wait_until = 0.0
                return False
            time.sleep(min(1.0, max(0.0, end - time.time())))
        self.wait_until = 0.0
        return True

    def run(self):
        idle_since = time.time()
        while not self.stop_flag.is_set():
            job = None if self.paused.is_set() else self.store.next_queued()
            if not job:
                if self.llm and time.time() - idle_since > IDLE_STOP_S:
                    self._stop_llm()
                time.sleep(2)
                continue
            if time.time() < self.cooldown_until:  # polite pause since the last job
                self.wait_until, self.wait_why = self.cooldown_until, "pause before the next job"
                time.sleep(1)
                continue
            self.current = job["id"]
            try:
                self.process(job)
            except Exception as e:  # never let one job kill the worker; park it for a human
                self.last_error = repr(e)
                self.store.update(job["id"], status="needs_review", reason=f"worker error: {e!r}"[:300],
                                  detail={"traceback": traceback.format_exc()[-2000:]})
            self.current = None
            self.cooldown_until = time.time() + settings.load()["pause_seconds"]
            idle_since = time.time()
        self._stop_llm()

    # --- one search attempt: pick a link, and download it ---------------------------------------
    def _attempt(self, sess, job, start, avoid, **kw):
        """Returns (outcome, quarantined path or None, problem text). A pick that opens a web page instead of a
        file is a problem we can route around: remember the link and let the caller try something else."""
        out = find_file(self._ensure_llm(), sess, job["title"], start, avoid=avoid, **kw)
        if out.result != "download" or out.link is None:
            return out, None, ""
        self.store.update(job["id"], status="downloading", chosen_url=out.link.href)
        try:
            return out, sess.download(out.link, max_bytes=job["max_mb"] * 1.05e6 if job["max_mb"] else None), ""
        except NotAFile as e:
            avoid.add(out.link.href)
            if not out.page_dest:
                self.store.update(job["id"], status="searching", chosen_url=None)
            return out, None, str(e)[:300]

    def _search_all(self, sess, job, profile, recipes, anysite, deadline):
        """Try search words (most specific first) on every allowed site, then fresh words, until a file arrives or the
        time budget is spent. Returns (outcome, quarantined, steps, tried queries, last page problem, why we stopped)."""
        st, jid, title = self.store, job["id"], job["title"]
        sites = ["*"] if anysite else profile["domains"]
        steps, tried, problem, avoid, first = [], [], "", set(), True
        last_site, last_picked = None, False
        browse_only = set()  # sites with no search box: other search words would just browse the same pages again
        done_cores = {}      # per site: the name-words already searched with real results; same words again = same results
        for _plan in range(MAX_PLANS):
            ladder = plan_queries(self._ensure_llm(), title, tried, site_search=not anysite)
            if not ladder:
                break
            live_log(f"search words: {' | '.join(ladder)}")
            todo, errors = [(q, d) for d in sites for q in ladder], {}  # finish one site before starting the next
            while todo:
                if self.stop_flag.is_set():
                    return None, None, steps, tried, problem, "the app was stopping"
                if time.time() >= deadline:
                    return None, None, steps, tried, problem, "the search time ran out"
                q, d = todo.pop(0)
                if d in browse_only or core_words(q) in done_cores.get(d, ()):
                    continue  # "The Sims 2 Xbox" after "The Sims 2" gives a site search the same results (or none)
                # the full pause protects a site from back-to-back requests and from a second download before the first
                # one is done; a plain search on a different site that picked nothing needs only a short breather
                pause = settings.load()["pause_seconds"]
                if d != last_site and not last_picked:
                    pause = min(pause, 5.0)
                if not first and not self._wait(pause, "pause before the next search", deadline):
                    return None, None, steps, tried, problem, "the search time ran out"
                first, last_site, last_picked = False, d, False
                where = "web search" if anysite else d
                st.update(jid, status="searching", reason=f"searching {where} for {q!r}")
                live_log(f"trying {q!r} on {where}")
                start = "https://www.bing.com/" if anysite else f"https://{d}/"
                try:
                    out, quarantined, problem_now = self._attempt(sess, job, start, avoid, query=q, recipes=recipes,
                                                                  **({"web": True} if anysite else {"search": True}))
                except DownloadAborted:
                    raise
                except Exception as e:  # a dead or slow site: retry it once more later, and move on meanwhile
                    steps.append({"query": q, "url": where, "note": f"failed: {str(e)[:150]}"})
                    errors[(q, d)] = errors.get((q, d), 0) + 1
                    if errors[(q, d)] < 2:
                        todo.append((q, d))
                    continue
                steps += [{**s, "query": q} for s in out.steps]
                last_picked = out.link is not None  # it chose a file or a page to open: a download may have been tried
                if any("no search box" in s.get("note", "") for s in out.steps):
                    browse_only.add(d)
                problem = problem_now or problem
                if not anysite and not any("no result on the page mentions" in s.get("note", "") for s in out.steps):
                    done_cores.setdefault(d, set()).add(core_words(q))
                if out.page_dest and problem_now:  # the model found the item's own page; the file is behind a button
                    return out, None, steps, tried, problem_now, ""
                if quarantined:
                    return out, quarantined, steps, tried, problem, ""
            tried += ladder
        return None, None, steps, tried, problem, "every search word was tried"

    def process(self, job: dict):
        st = self.store
        cfg = settings.load()
        profile = st.profile(job["profile_id"])
        jid = job["id"]
        anysite = profile["domains"] == ["*"]
        recipes = st.recipes()
        st.update(jid, status="searching", reason="", attempts=job["attempts"] + 1)
        live_log(f"job #{jid}: {job['title']}")
        sess = Session(profile["domains"])
        try:
            if job.get("save_as"):  # save the page itself (PDF and/or HTML) instead of looking for a file on it
                st.update(jid, status="downloading", reason=f"saving the page as {job['save_as'].replace(',', ' and ').upper()}")
                try:
                    rec = save_page(sess, job, job["save_as"])
                except Exception as e:
                    st.update(jid, status="needs_review", reason=f"could not save the page: {str(e)[:250]}")
                    return
                st.update(jid, status=rec["outcome"], reason=rec["reason"][:300], file_path=rec["file"], chosen_url=rec["url"],
                          detail={"record": rec, "steps": [], "queries_tried": []})
                return
            if job["hint_url"]:  # the user named the start page: one look, no search words
                start = job["hint_url"]
                if not sess.allow.check(start)[0]:
                    st.update(jid, status="needs_review", reason=f"hint URL is outside the source profile: {start}")
                    return
                out, quarantined, problem = self._attempt(sess, job, start, set(), recipes=recipes)
                steps, tried, why_stopped = out.steps, [], ""
            else:
                deadline = time.time() + cfg["search_minutes"] * 60
                out, quarantined, steps, tried, problem, why_stopped = self._search_all(
                    sess, job, profile, recipes, anysite, deadline)
            detail = {"steps": steps, "queries_tried": tried}
            if quarantined is None:
                if problem:  # a page the tool could not get a file from: the user can open it by hand
                    reason = problem
                elif why_stopped:
                    reason = f"no matching file found ({why_stopped}). Searched for: " + "; ".join(repr(q) for q in tried[:4]) + ("; ..." if len(tried) > 4 else "")
                else:
                    last = steps[-1] if steps else {}
                    why = last.get("decision", {}).get("reason") or last.get("note") or "no steps"
                    reason = f"model found no matching link: {why}"
                st.update(jid, status="needs_review", reason=reason[:300], detail=detail)
                return
            st.update(jid, status="verifying", chosen_url=out.link.href, detail=detail)
            siblings = sess.links() if sess.page.url else []
            rec = finish(sess, title=job["title"], link=out.link, quarantined=quarantined, siblings=siblings,
                         min_mb=job["min_mb"], max_mb=job["max_mb"], override_sha256=job["sha256"], force_review=anysite)
            detail["record"] = rec
            st.update(jid, status="verified" if rec["outcome"] == "verified" else "needs_review",
                      reason=rec["reason"], file_path=rec["file"], detail=detail)
        except DownloadAborted as e:
            st.update(jid, status="needs_review", reason=str(e)[:300])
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


def clear_queue(store: Store) -> int:
    """Drop every job that has not started yet. A job already being worked on is left alone."""
    n = 0
    for j in store.jobs("queued"):
        store.update(j["id"], status="discarded", reason="removed from the queue by hand")
        n += 1
    return n


def discard_all_review(store: Store) -> int:
    """Discard every job waiting in the review queue (deleting their files)."""
    n = 0
    for j in store.jobs("needs_review"):
        discard(store, j["id"])
        n += 1
    return n


def discard(store: Store, jid: int):
    job = store.job(jid)
    if not job or job["status"] != "needs_review":
        raise ValueError("only review jobs can be discarded")
    _drop_review_file(job)
    store.update(jid, status="discarded", reason=f"discarded by hand (was: {job['reason']})"[:300], file_path=None)
