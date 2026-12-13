"""Model clients (standard library only): a llama.cpp server launcher with a schema-constrained chat, and an OpenRouter
client with the same chat_json() interface, so the rest of the engine does not care which one it talks to."""
import json
import os
import re
import socket
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

from .config import HOME

OPENROUTER_API = "https://openrouter.ai/api/v1"
KEY_FILE = HOME / "data" / "openrouter.key"  # one line; lives in the data folder, which is never committed or shown on the page
DEFAULT_OPENROUTER_MODEL = "google/gemma-4-26b-a4b-it"


def openrouter_key() -> str:
    """The OpenRouter API key: data\\openrouter.key, or the OPENROUTER_API_KEY environment variable. Empty if there is none."""
    try:
        k = KEY_FILE.read_text(encoding="utf-8-sig").strip()
    except OSError:
        k = ""
    return k or os.environ.get("OPENROUTER_API_KEY", "").strip()


def save_openrouter_key(key: str):
    key = key.strip()
    if not re.fullmatch(r"[A-Za-z0-9_\-]{20,200}", key):
        raise ValueError("That does not look like an OpenRouter key (letters, digits, - and _ only).")
    KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    KEY_FILE.write_text(key, encoding="utf-8")


_MODELS_CACHE = {"t": 0.0, "data": []}


def openrouter_models() -> list[dict]:
    """Models OpenRouter offers that can return schema-constrained JSON (the public list needs no key). Cached 10 minutes."""
    if time.time() - _MODELS_CACHE["t"] < 600 and _MODELS_CACHE["data"]:
        return _MODELS_CACHE["data"]
    with urllib.request.urlopen(urllib.request.Request(OPENROUTER_API + "/models"), timeout=30) as r:
        raw = json.load(r)["data"]
    out = []
    for m in raw:
        params = m.get("supported_parameters") or []
        if "structured_outputs" not in params and "response_format" not in params:
            continue
        price = lambda k: float((m.get("pricing") or {}).get(k) or 0) * 1e6
        pin, pout = price("prompt"), price("completion")
        out.append({"id": m["id"], "name": m.get("name") or m["id"], "context": m.get("context_length"),
                    "in_per_m": round(pin, 3) if pin >= 0 else None, "out_per_m": round(pout, 3) if pout >= 0 else None})
    out.sort(key=lambda m: m["id"])
    _MODELS_CACHE.update(t=time.time(), data=out)
    return out


def openrouter_web_search(query: str, model: str, max_results=8) -> list[dict]:
    """Web search through OpenRouter's web plugin (an API, no search page to scrape): [{title, url, content}].
    Costs a few cents per 10 searches on top of the model call."""
    body = {"model": model, "max_tokens": 30, "messages": [{"role": "user", "content": query}],
            "plugins": [{"id": "web", "max_results": max_results}]}
    data = OpenRouterClient(model)._post(body)
    out = []
    for a in data["choices"][0]["message"].get("annotations") or []:
        c = a.get("url_citation") or a
        if c.get("url"):
            out.append({"title": (c.get("title") or "").strip(), "url": c["url"].split("#")[0],
                        "content": " ".join((c.get("content") or "").split())})
    return out


class OpenRouterClient:
    """chat_json() against OpenRouter's OpenAI-compatible API. Page text goes to OpenRouter and the model provider."""

    def __init__(self, model: str):
        self.model = model

    def start(self):
        if not openrouter_key():
            raise RuntimeError("No OpenRouter key: put it in the settings, or switch to the local model.")
        return self

    def stop(self):
        pass

    def _post(self, body: dict) -> dict:
        req = urllib.request.Request(OPENROUTER_API + "/chat/completions", json.dumps(body).encode(),
                                     {"Content-Type": "application/json", "Authorization": "Bearer " + openrouter_key()})
        for wait in (5, 15, 40, None):  # rate limits and provider hiccups are retried; the key is never put in messages
            try:
                with urllib.request.urlopen(req, timeout=180) as r:
                    return json.load(r)
            except urllib.error.HTTPError as e:
                msg = e.read().decode("utf-8", "replace")[:300]
                if e.code in (429, 500, 502, 503, 504) and wait:
                    time.sleep(wait)
                    continue
                raise RuntimeError(f"OpenRouter error {e.code}: {msg}") from None
            except (urllib.error.URLError, TimeoutError) as e:
                if wait:
                    time.sleep(wait)
                    continue
                raise RuntimeError(f"cannot reach OpenRouter: {e}") from None

    def chat_json(self, system: str, user: str, schema: dict, max_tokens=120) -> dict:
        body = {"model": self.model, "temperature": 0, "max_tokens": max(max_tokens, 400),  # headroom for models that think first
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "response_format": {"type": "json_schema", "json_schema": {"name": "step", "strict": True, "schema": schema}}}
        t0 = time.time()
        try:
            data = self._post(body)
        except RuntimeError as e:
            if not re.search(r"error (400|404|422)", str(e)):
                raise
            # this model or provider cannot constrain output to a schema: ask for JSON in words and check it ourselves
            body["response_format"] = {"type": "json_object"}
            body["messages"][0]["content"] = system + "\nReply with one JSON object that matches this schema: " + json.dumps(schema)
            data = self._post(body)
        text = (data["choices"][0]["message"].get("content") or "").strip()
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            raise RuntimeError(f"the model returned no JSON: {text[:120]!r}")
        out = json.loads(m.group(0))
        for k in schema.get("required", []):  # providers do not always enforce the schema: fill harmless defaults
            if k not in out:
                t = (schema.get("properties", {}).get(k) or {}).get("type")
                if t not in ("string", "integer", "number"):
                    raise RuntimeError(f"the model's JSON lacks {k!r}")
                out[k] = "" if t == "string" else 0
        return {"json": out, "seconds": time.time() - t0, "usage": data.get("usage", {})}


SERVER_EXE = HOME / "runtime" / "llama.cpp" / "llama-server.exe"
MODELS_DIR = HOME / "models"


class LlamaServer:
    def __init__(self, model_file, port=None, ctx=8192, exe=None, extra_args=()):
        if port is None:  # a free port, so a left-over server can never answer in place of this one
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                port = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"
        # no -t: llama.cpp picks the thread count from the processor's physical (performance) cores
        self.cmd = [str(exe or SERVER_EXE), "-m", str(MODELS_DIR / model_file), "--port", str(port),
                    "--host", "127.0.0.1", "-c", str(ctx), "--no-webui", *extra_args]
        self.proc = None

    def start(self, timeout=300):
        log = open(HOME / "data" / "llama-server.log", "wb") if (HOME / "data").exists() else subprocess.DEVNULL
        self.proc = subprocess.Popen(self.cmd, stdout=log, stderr=subprocess.STDOUT, creationflags=0x08000000)  # no console window
        t0 = time.time()
        while time.time() - t0 < timeout:
            if self.proc.poll() is not None:
                raise RuntimeError(f"llama-server exited early (code {self.proc.returncode}); see data/llama-server.log")
            try:
                with urllib.request.urlopen(self.url + "/health", timeout=2) as r:
                    if r.status == 200:
                        return self
            except Exception:
                time.sleep(1)
        raise TimeoutError("llama-server did not become healthy")

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(15)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def __enter__(self):
        return self.start()

    def __exit__(self, *a):
        self.stop()

    def chat_json(self, system: str, user: str, schema: dict, max_tokens=120) -> dict:
        """One fresh single-turn conversation; the reply is grammar-constrained to `schema`."""
        body = {
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": 0, "max_tokens": max_tokens, "cache_prompt": True,
            "response_format": {"type": "json_schema", "json_schema": {"name": "step", "strict": True, "schema": schema}},
            "chat_template_kwargs": {"enable_thinking": False},  # no hidden reasoning: slow and unneeded
        }
        req = urllib.request.Request(self.url + "/v1/chat/completions", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
        t0 = time.time()
        with urllib.request.urlopen(req, timeout=900) as r:
            data = json.load(r)
        text = data["choices"][0]["message"]["content"]
        return {"json": json.loads(text), "seconds": time.time() - t0, "usage": data.get("usage", {}),
                "timings": data.get("timings", {})}  # llama.cpp's own prompt/generation speeds (tokens per second)
