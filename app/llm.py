"""llama.cpp server launcher and a schema-constrained chat client (standard library only)."""
import json
import subprocess
import time
import urllib.request
from pathlib import Path

from .config import REPO_ROOT

SERVER_EXE = REPO_ROOT / "runtime" / "llama.cpp" / "llama-server.exe"
MODELS_DIR = REPO_ROOT / "models"


class LlamaServer:
    def __init__(self, model_file: str, port=8089, ctx=8192, threads=8, extra_args=()):
        self.url = f"http://127.0.0.1:{port}"
        self.cmd = [str(SERVER_EXE), "-m", str(MODELS_DIR / model_file), "--port", str(port),
                    "--host", "127.0.0.1", "-c", str(ctx), "-t", str(threads), "--no-webui", *extra_args]
        self.proc = None

    def start(self, timeout=300):
        log = open(REPO_ROOT / "data" / "llama-server.log", "wb") if (REPO_ROOT / "data").exists() else subprocess.DEVNULL
        self.proc = subprocess.Popen(self.cmd, stdout=log, stderr=subprocess.STDOUT)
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
        return {"json": json.loads(text), "seconds": time.time() - t0, "usage": data.get("usage", {})}
