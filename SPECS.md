\# Auto Downloader: design (2026-11-30)

&#x20;

Source: the "Offline File Fetcher: Local LLM Browser Agent Design" doc made in chat. This is a Markdown copy for the project, so Claude Code can read it on the Dell.

&#x20;

\## Goal

Give the system a list of titles and a list of allowed websites. It runs unattended for hours or days, fetches each file through normal HTTP downloads, verifies it, and queues anything unverifiable for review. Accuracy and safety matter more than speed.

&#x20;

\- Machine: Dell OptiPlex 5090 Micro (10th or 11th gen Intel Core, integrated UHD graphics, up to 64 GB DDR4, two slots). CPU-only inference, 16 GB RAM.

\- Files: ISO images and plain data files. No documents or executables.

\- Out of scope: torrents, paywalled sources, captcha solving.

\- Core rule: the model never gets to leave the allowlist or run anything. Code enforces the rules; the model only picks which link to click.

\## Architecture

Job list (titles + source profile) -> harness loop (one title per run) <-> local model (llama.cpp) picks link N from a numbered list -> Playwright browser (allowlist only) -> quarantine folder (never opened or run) -> verify (hash, type, size, title, ClamAV) -> all pass? yes: library folder with JSON record; no: review queue.

&#x20;

\## Harness

Recommendation: a small custom Python loop on plain Playwright, llama.cpp server as the model backend.

&#x20;

| Option | Fit |

| --- | --- |

| Custom loop on Playwright | Best. Allowlist, download capture and verification are code. |

| local-browser-agent (github.com/michal-koniu/local-browser-agent) | About 1,300 lines on Playwright MCP, built for local models. Borrow ideas. Its benchmark claim (23/24 vs browser-use 15/24) is unverified. |

| Playwright MCP (github.com/microsoft/playwright-mcp) | Accessibility-tree text, no vision needed. Still needs a client loop and guardrails. |

| browser-use | Heavier; small model has too much freedom. |

| OpenCode, Pi, OMP | Coding-oriented; wrong shape. |

&#x20;

Constrain each step to "pick link number N, or give up", with the reply forced into a JSON schema (llama.cpp grammar). Reset the conversation per title; keep each page view under about 2,000 tokens.

&#x20;

\## Model (16 GB, CPU only)

Q4 quantization, llama.cpp, 8k to 16k context.

&#x20;

| Model | Approx. Q4 size (estimate) | Fit |

| --- | --- | --- |

| Qwen3.5-9B | about 5.5 GB | First pick |

| Gemma 4 12B | about 7 to 8 GB | Second pick |

| Gemma 4 E4B | about 3 to 5 GB | Fast fallback |

| Gemma 4 26B-A4B (MoE) | about 14 to 16 GB | Needs 32 GB in practice |

&#x20;

One open-source engine's benchmark (pkg.go.dev/github.com/ThiraSoft/golem, i7-9700K, Q4\_0): 12B about 5 tok/s generating and 42 tok/s reading; 26B-A4B about 13 and 51. Expect the same order of magnitude. Upgrade path: 32 GB RAM. Measure the 9B on twenty real tasks before buying. None of these is proven on your target sites.

&#x20;

\## Downloads and verification

Playwright emits a `download` event per file; files go to a temp folder and are deleted when the browser context closes, so save them out with `save\_as` first (playwright.dev/python/docs/downloads).

&#x20;

1\. Allowlist: intercept every request with `context.route`; abort anything outside the active source profile.

2\. Pop-ups: close any tab the model did not request; add an ad/tracker domain blocklist in the same handler.

3\. Quarantine: separate folder, never opened or executed, unprivileged user, container if possible.

4\. Type and size: allowed extensions only (.iso, .img, .bin, .csv, .gz...), check file signatures, per-item size range.

5\. Cryptographic check (strongest): fetch the distro's SHA256SUMS (and signature) from the same allowlisted site; optional per-item sha256 overrides.

6\. Title match: fuzzy match filename and link text to the requested title; the model must cite the link it clicked.

7\. ClamAV on every file, as a secondary check.

8\. Outcome: verified files go to the library with a JSON record (URL, hash, time, checks). Everything else goes to the review queue.

Page text is untrusted. The model only chooses from a numbered list the harness builds.

&#x20;

\## Site playbooks (learning without training)

The small model does not learn; the harness remembers for it. Notes live in SQLite keyed by domain, and the harness loads a site's notes into the prompt whenever the browser opens a page on that domain.

&#x20;

\- Site notes: for example, "on this site the real download is the link labelled Mirror, never the green Download button." You add them in the web page. After a failure, or a success that took many steps, the system proposes a short note; you approve or edit it before it is saved, because a wrong auto-written note would quietly harm later runs.

\- Global notes: rules for every site, such as never clicking anything labelled "Download manager" or "Start now."

\- Replayable paths: record the click sequence that worked. Next time the harness tries that path first and calls the model only if it breaks. Faster and more reliable than having a 9B model rediscover the page.

\- Limits: notes are prompt text and path hints only. They cannot widen the allowlist or skip verification; a replayed download goes through the same checks.

\## Ad blocker setup (test first on the Dell)

The default is the domain blocklist in the request handler. To also load uBlock Origin, launch a persistent Chromium context with the extension loaded from an unpacked folder. Whether extensions work in headless mode is unclear from what I found, with sources disagreeing. Test early; the fallback is a headed browser on a virtual display. The exact launch flags are not verified.

&#x20;

\## Front end and saved source lists

One FastAPI service, one HTML page, SQLite. No Node build.

&#x20;

\- Source profiles: named, reusable sets of allowed domains.

\- Jobs: paste titles, optionally hint URL, size range, sha256.

\- Progress table: queued, searching, downloading, verified, needs review, with reasons.

\- Review queue: accept, retry or discard.

\- Notes editor: per-site and global playbook notes, with proposed notes awaiting approval.

```csv

title,hint\_url,min\_mb,max\_mb,sha256

Debian 12 netinst amd64,https://cdimage.debian.org/,300,800,

Some dataset v2,,50,5000,

```

&#x20;

Install: Python, `playwright` with its own bundled Chromium (installed by `playwright install`), a llama.cpp server binary and a GGUF model, ClamAV from the OS package manager. Optional Docker Compose.

&#x20;

\## Build plan

1\. Day 1: llama.cpp with Qwen3.5-9B Q4; measure tokens per second on the Dell.

2\. Days 2 to 3: Playwright loop with allowlist route handler, download capture, checksum check; test on one distro mirror.

3\. Days 4 to 5: numbered-link prompt with schema-constrained replies; run twenty real titles and record the hit rate.

4\. Week 2: ClamAV, review queue, web page, saved source profiles.

5\. After that: site playbooks, replayable paths, and the ad blocker extension test.

\## Risks

\- Wrong file chosen: hashes where available, title and size checks elsewhere, review queue.

\- JavaScript-hidden links or captchas: give up and queue; do not defeat captchas.

\- Stalled huge downloads: per-file timeouts, resume, disk quota on quarantine.

\- Small-model drift: fresh conversation per title, short page views.

\- Pop-up chains through allowlisted ad hosts: keep blocklist current, log blocked requests.

\- Bad playbook notes: require approval before any auto-proposed note is saved.

