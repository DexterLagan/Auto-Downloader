"""SQLite store for source profiles and jobs. One connection, guarded by a lock (worker + web threads)."""
import csv
import io
import json
import os
import re
import sqlite3
import threading
from datetime import datetime, timezone
from urllib.parse import quote, quote_plus, urlparse

from .config import HOME

DB_PATH = HOME / "data" / "autodl.db"
ANY_SITE = "Any site (web search)"
STATUSES = ("queued", "searching", "downloading", "verifying", "verified", "needs_review", "discarded")

SCHEMA = """
CREATE TABLE IF NOT EXISTS profiles (
  id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, domains TEXT NOT NULL, created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY, profile_id INTEGER NOT NULL REFERENCES profiles(id),
  title TEXT NOT NULL, hint_url TEXT, min_mb REAL, max_mb REAL, sha256 TEXT,
  status TEXT NOT NULL DEFAULT 'queued', reason TEXT DEFAULT '', chosen_url TEXT, file_path TEXT,
  attempts INTEGER NOT NULL DEFAULT 0, detail TEXT DEFAULT '{}', created TEXT NOT NULL, updated TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status);
CREATE TABLE IF NOT EXISTS recipes (
  domain TEXT PRIMARY KEY, data TEXT NOT NULL, created TEXT NOT NULL);
"""


def parse_save(text) -> str:
    """'pdf', 'html', 'pdf+html' or 'both' -> 'pdf', 'html' or 'pdf,html'; '' means an ordinary file download."""
    t = (text or "").strip().lower()
    if not t:
        return ""
    found = {"pdf", "html"} if t == "both" else set(re.split(r"[+,\s/&]+", t)) - {""}
    if not found or found - {"pdf", "html"}:
        raise ValueError(f"unknown page format {text!r}: use pdf, html or both")
    return ",".join(f for f in ("pdf", "html") if f in found)


def site_key(host: str) -> str:
    host = (host or "").lower()
    return host[4:] if host.startswith("www.") else host


def make_recipe(search_url: str, query: str, file_url: str) -> tuple[str, dict]:
    """Derive what to reuse for a site from one worked example.
    search_template: the search-results URL with the example query replaced by {q}.
    file: where the files live (host, folder prefix, extension), used to rank links on later pages."""
    search_url, query, file_url = search_url.strip(), query.strip(), file_url.strip()
    for u in (search_url, file_url):
        if u and urlparse(u).scheme not in ("http", "https"):
            raise ValueError(f"not a web address: {u}")
    if not search_url and not file_url:
        raise ValueError("give a search-results address, a file address, or both")
    data = {}
    if search_url:
        if not query:
            raise ValueError("say which search words appear in the search-results address")
        for style, v in (("plus", quote_plus(query)), ("pct", quote(query)), ("raw", query)):
            i = search_url.lower().find(v.lower())
            if i >= 0:
                data["search_template"] = search_url[:i].replace("{", "%7B") + "{q}" + search_url[i + len(v):].replace("{", "%7B")
                data["q_style"] = style
                break
        else:
            raise ValueError("those search words were not found in the search-results address")
    if file_url:
        f = urlparse(file_url)
        data["file"] = {"host": site_key(f.hostname), "path_prefix": f.path.rsplit("/", 1)[0] + "/",
                        "ext": os.path.splitext(f.path)[1].lower()}
    host = urlparse(search_url or file_url).hostname
    return site_key(host), data


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def clean_domain(d: str) -> str:
    """Accept 'example.org' only (a bare hostname). Reject schemes, paths, ports, wildcards."""
    d = d.strip().lower()
    if not d or any(c in d for c in "/:*@ ?#") or "." not in d or d.startswith(".") or d.endswith("."):
        raise ValueError(f"not a plain domain name: {d!r}")
    return d


class Store:
    def __init__(self, path=DB_PATH):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        with self.lock:
            self.db.executescript(SCHEMA)
            try:  # older databases lack this column: '' = download a file, else 'pdf', 'html' or 'pdf,html'
                self.db.execute("ALTER TABLE jobs ADD COLUMN save_as TEXT NOT NULL DEFAULT ''")
            except sqlite3.OperationalError:
                pass
            # built-in profile with no domain limit: jobs start from a web search (see allowlist "*")
            self.db.execute("INSERT OR IGNORE INTO profiles(name,domains,created) VALUES(?,?,?)",
                            (ANY_SITE, '["*"]', now()))
            # a crash can leave jobs mid-flight; put them back in the queue on startup
            self.db.execute("UPDATE jobs SET status='queued', reason='restarted' "
                            "WHERE status IN ('searching','downloading','verifying')")
            self.db.commit()

    def _q(self, sql, args=(), commit=False):
        with self.lock:
            cur = self.db.execute(sql, args)
            if commit:
                self.db.commit()
            return cur

    # --- profiles ------------------------------------------------------
    def add_profile(self, name: str, domains: list[str]) -> int:
        doms = sorted({clean_domain(d) for d in domains})
        if not name.strip() or not doms:
            raise ValueError("a profile needs a name and at least one domain")
        cur = self._q("INSERT INTO profiles(name,domains,created) VALUES(?,?,?)",
                      (name.strip(), json.dumps(doms), now()), commit=True)
        return cur.lastrowid

    def profiles(self):
        # the built-in "any site" profile first, so it is the default choice
        return [{**dict(r), "domains": json.loads(r["domains"])}
                for r in self._q("SELECT * FROM profiles ORDER BY domains != '[\"*\"]', name")]

    def update_profile(self, pid: int, name: str, domains: list[str]):
        p = self.profile(pid)
        if not p:
            raise ValueError("unknown profile")
        if p["domains"] == ["*"]:
            raise ValueError("the built-in 'any site' profile cannot be edited")
        doms = sorted({clean_domain(d) for d in domains})
        if not name.strip() or not doms:
            raise ValueError("a profile needs a name and at least one domain")
        try:
            self._q("UPDATE profiles SET name=?, domains=? WHERE id=?", (name.strip(), json.dumps(doms), pid), commit=True)
        except sqlite3.IntegrityError:
            raise ValueError("another profile already has that name")

    # --- taught sites ---------------------------------------------------
    def recipes(self):
        return [{"domain": r["domain"], **json.loads(r["data"])} for r in self._q("SELECT * FROM recipes ORDER BY domain")]

    def add_recipe(self, search_url: str, query: str, file_url: str) -> str:
        domain, data = make_recipe(search_url, query, file_url)
        old = self._q("SELECT data FROM recipes WHERE domain=?", (domain,)).fetchone()
        if old:  # teaching more about the same site adds to what is known
            data = {**json.loads(old["data"]), **data}
        self._q("INSERT OR REPLACE INTO recipes(domain,data,created) VALUES(?,?,?)", (domain, json.dumps(data), now()), commit=True)
        return domain

    def delete_recipe(self, domain: str):
        self._q("DELETE FROM recipes WHERE domain=?", (domain,), commit=True)

    def profile(self, pid: int):
        r = self._q("SELECT * FROM profiles WHERE id=?", (pid,)).fetchone()
        return {**dict(r), "domains": json.loads(r["domains"])} if r else None

    def delete_profile(self, pid: int):
        p = self.profile(pid)
        if p and p["domains"] == ["*"]:
            raise ValueError("the built-in 'any site' profile cannot be deleted")
        if self._q("SELECT 1 FROM jobs WHERE profile_id=? AND status IN ('queued','searching','downloading','verifying')",
                   (pid,)).fetchone():
            raise ValueError("profile has active jobs")
        self._q("DELETE FROM profiles WHERE id=?", (pid,), commit=True)

    # --- jobs ----------------------------------------------------------
    def add_jobs(self, profile_id: int, text: str, save: str = "") -> int:
        """`text` is either one title per line, or CSV with header title,hint_url,min_mb,max_mb,sha256[,save].
        With `save` ('pdf', 'html' or 'both'), or a save column, a job saves a web page instead of downloading a file:
        it then needs an address, and a plain line is taken as the address."""
        text = text.strip()
        if not text:
            return 0
        default_save = parse_save(save)
        rows = []
        if text.lower().startswith("title,"):
            for r in csv.DictReader(io.StringIO(text)):
                rows.append(r)
        elif default_save:
            for ln in text.splitlines():
                if ln.strip():
                    rows.append({"title": ln.strip(), "hint_url": ln.strip()})
        else:
            rows = [{"title": ln.strip()} for ln in text.splitlines() if ln.strip()]
        n = 0
        for r in rows:
            title = (r.get("title") or "").strip()
            if not title:
                continue
            hint = (r.get("hint_url") or "").strip() or None
            if hint and urlparse(hint).scheme not in ("http", "https"):
                raise ValueError(f"hint_url must be http(s): {hint}")
            save_as = parse_save(r.get("save") or "") or default_save
            if save_as and not hint:
                raise ValueError(f"{title!r}: saving a page needs its address (a line that starts with http:// or https://)")
            num = lambda k: float(r[k]) if (r.get(k) or "").strip() else None
            sha = (r.get("sha256") or "").strip().lower() or None
            if sha and (len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha)):
                raise ValueError(f"bad sha256 for {title!r}")
            self._q("INSERT INTO jobs(profile_id,title,hint_url,min_mb,max_mb,sha256,save_as,created,updated) VALUES(?,?,?,?,?,?,?,?,?)",
                    (profile_id, title, hint, num("min_mb"), num("max_mb"), sha, save_as, now(), now()))
            n += 1
        with self.lock:
            self.db.commit()
        return n

    def jobs(self, status=None):
        sql = ("SELECT j.*, p.name AS profile_name FROM jobs j JOIN profiles p ON p.id=j.profile_id "
               + ("WHERE j.status=? " if status else "") + "ORDER BY j.id DESC")
        return [self._job(r) for r in self._q(sql, (status,) if status else ())]

    def job(self, jid: int):
        r = self._q("SELECT j.*, p.name AS profile_name FROM jobs j JOIN profiles p ON p.id=j.profile_id WHERE j.id=?",
                    (jid,)).fetchone()
        return self._job(r) if r else None

    @staticmethod
    def _job(r):
        d = dict(r)
        d["detail"] = json.loads(d["detail"] or "{}")
        return d

    def delete_discarded(self) -> int:
        """Remove discarded jobs from the list (their files were already deleted when they were discarded)."""
        n = self._q("SELECT COUNT(*) AS n FROM jobs WHERE status='discarded'").fetchone()["n"]
        self._q("DELETE FROM jobs WHERE status='discarded'", commit=True)
        return n

    def next_queued(self):
        r = self._q("SELECT id FROM jobs WHERE status='queued' ORDER BY id LIMIT 1").fetchone()
        return self.job(r["id"]) if r else None

    def update(self, jid: int, **fields):
        if "detail" in fields:
            fields["detail"] = json.dumps(fields["detail"])
        fields["updated"] = now()
        cols = ", ".join(f"{k}=?" for k in fields)
        self._q(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), jid), commit=True)

    def counts(self):
        return {r["status"]: r["n"] for r in self._q("SELECT status, COUNT(*) n FROM jobs GROUP BY status")}
