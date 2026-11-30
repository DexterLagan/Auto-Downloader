"""Allowlist and ad/tracker blocking. Code enforces this; the model never sees or edits it."""
from urllib.parse import urlparse

# Small starter blocklist for ad/tracker hosts (applies even inside an allowed domain tree).
BLOCKED_HOSTS = {
    "doubleclick.net", "googlesyndication.com", "googleadservices.com", "google-analytics.com",
    "googletagmanager.com", "adservice.google.com", "adnxs.com", "taboola.com", "outbrain.com",
    "popads.net", "popcash.net", "propellerads.com", "exoclick.com", "juicyads.com",
}

LOCAL_SCHEMES = ("data:", "blob:", "about:")
BLOCKED_RESOURCE_TYPES = {"image", "media", "font"}  # not needed to pick a link; saves bandwidth


def _norm(domain: str) -> str:
    return domain.strip().lower().lstrip(".")


def host_matches(host: str, domains: set[str]) -> bool:
    host = host.lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in domains)


class Allowlist:
    def __init__(self, domains):
        self.domains = {_norm(d) for d in domains if d.strip()}
        self.blocked_log: list[tuple[str, str]] = []  # (url, reason)

    def check(self, url: str) -> tuple[bool, str]:
        """Return (allowed, reason)."""
        if url.startswith(LOCAL_SCHEMES):
            return True, "local scheme"
        p = urlparse(url)
        if p.scheme not in ("http", "https"):
            return False, f"scheme {p.scheme!r}"
        host = p.hostname or ""
        if host_matches(host, BLOCKED_HOSTS):
            return False, "ad/tracker blocklist"
        if not host_matches(host, self.domains):
            return False, "not in allowlist"
        return True, "allowed"

    def route_handler(self, route):
        req = route.request
        ok, reason = self.check(req.url)
        if ok and req.resource_type in BLOCKED_RESOURCE_TYPES:
            ok, reason = False, f"resource type {req.resource_type}"
        if ok:
            route.continue_()
        else:
            self.blocked_log.append((req.url, reason))
            route.abort()
