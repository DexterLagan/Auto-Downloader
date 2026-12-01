# Auto-Downloader

An unattended, offline-first file fetcher. Give it a list of **titles** and a list of **allowed websites**; a small local LLM (CPU-only) finds the right download link on those sites, the harness downloads it through normal HTTP, verifies it, and queues anything it cannot verify for human review.

Accuracy and safety matter more than speed. It is designed to run for hours or days without supervision.

> Full design: see [SPECS.md](SPECS.md) (kept in the repo as the reference). This README summarises it and records the decisions made since.

## Status

Day 1 (model benchmarks) and Day 2 (Playwright harness core) are done. The model does not drive the loop yet; Day 2 uses a token-matching stand-in chooser. Feasibility on the target machine was checked on 2026-11-30 (see [Target hardware](#target-hardware)).

### Day 3 result (2026-12-01): model picks the link

`app\llm.py` starts `llama-server` and forces each reply into a JSON schema (`action` = download / open / give_up, `link` = number, short `reason`; thinking off, temperature 0, fresh conversation per step). `app\chooser.py` builds the numbered list: the code first drops sort links, parent folders, checksum/signature/torrent files and ranks the rest by title-token overlap (at most 60 shown), then the model chooses; up to 4 steps. `app\day3_cases.py` holds 20 titles with known answers on four mirrors (Debian live/netinst/DVD, Alpine, Arch, Ubuntu), including two titles that do not exist and should be given up. Dry run: the chosen link is recorded, nothing is downloaded. Per-case traces are in `results\day3-*.json`.

| Model | Correct | Wall time (20 cases) | Typical per step |
|---|---|---|---|
| Gemma 4 E4B | **19 / 20** | 8 min | 10-30 s |
| Qwen3.5-9B | **18 / 20** | 15 min | 20-55 s |

- **E4B's one miss:** "Alpine extended x86_64 latest release" -> picked 3.24.0 instead of the newest final release (3.24.4). The prompt says newest final release when no version is named, and the small model did not apply it.
- **9B's two misses** (Debian live "standard" and Debian DVD-1) were navigation: it chose to open a parent folder instead of downloading or giving up, wandered up the tree and ended without a file. The queue would have caught it (no file chosen means review), but the harness should simply never offer links that go up the path.
- Both models got every give-up case right and every two-step folder hop right (Arch, Ubuntu).
- Caveats: the 20 cases are four well-organised mirrors with clean file names, and the code's ranking puts the best match near the top of the list, so these numbers are an upper bound for messier real sites. Small sample, so 18 vs 19 is not a meaningful difference. The 9B model is about twice as slow.
- Bugs found and fixed while testing: pages sometimes loaded blank (no title, 0 links) while the model server was running, which looked like 9 model failures; pages are now loaded to the `load` event and retried until a link exists. The first answer key was stale (Alpine published 3.24.4 mid-test).
- Next candidates (not applied, so as not to tune on the test set): drop links to ancestor folders in `candidates()`; for unversioned titles, sort versions in code and show the newest first.

### Day 2 result (2026-11-30)

Portable Python 3.13.17 (embeddable zip), Playwright 1.65.2 and its Chromium all live under `runtime\`. Code in `app\`:

| File | Role |
|---|---|
| `config.py` | Paths (`D:\Auto-Downloads`, override with `AUTODL_ROOT`), allowed extensions |
| `allowlist.py` | Domain allowlist (exact or subdomain, no suffix tricks), ad/tracker blocklist, `context.route` handler |
| `fetcher.py` | Browser session, numbered link list, popup closing, download capture with `save_as`, checksum lookup, move to library or review with a JSON record |
| `verify.py` | Extension, size, file-signature, title-match and sha256 checks |
| `test_day2.py` | Offline checks plus a live run |

Run the test: `runtime\python\python.exe -m app.test_day2`

Live test on the Alpine mirror (166 links on the page, many near-identical versions): the page was refused outside the allowlist both by code and by the route handler, the correct `alpine-virt-3.24.3-x86_64.iso` (67 MB) was chosen, downloaded to quarantine, checked against the site's `.iso.sha256`, and moved to `library\` with its JSON record. A fake ISO with a wrong hash fails the signature and sha256 checks.

Policy choices made in code: a file with no published checksum goes to the review queue rather than the library; redirects on checksum fetches are followed by hand so every hop is allowlist-checked; ClamAV is recorded as `skipped` until Week 2. Not yet exercised: pop-up closing, stalled-download timeouts and resume, headed mode, a real model choosing links.

## Core rule

**The model never leaves the allowlist and never runs anything.** Code enforces every rule; the model only picks "link N" from a numbered list the harness builds, or gives up. Page text is treated as untrusted.

## Scope

- **In:** ISO images and plain data files (`.iso`, `.img`, `.bin`, `.csv`, `.gz`, ...).
- **Out:** documents, executables, torrents, paywalled sources, captcha solving.

## Locations

| What | Where |
|---|---|
| Downloads root | `D:\Auto-Downloads` |
| Quarantine (never opened or executed) | `D:\Auto-Downloads\quarantine` |
| Verified library | `D:\Auto-Downloads\library` (each file has a JSON record) |
| Review queue | `D:\Auto-Downloads\review` |
| App, models, browser, database | inside this repo folder (self-contained, see below) |

D: has about 3.4 TB free, so the quarantine disk quota in the spec is a safety limit rather than a necessity.

## Architecture

```
Job list (titles + source profile)
   -> harness loop (one title per run)  <->  local model (llama.cpp) picks link N
   -> Playwright browser (allowlist only)
   -> quarantine folder
   -> verify: hash, type, size, title, ClamAV
        pass -> library + JSON record
        fail -> review queue
```

- **Harness:** small custom Python loop on plain Playwright; llama.cpp server as the model backend.
- **Each step:** "pick link number N, or give up", reply forced into a JSON schema via llama.cpp grammar. Fresh conversation per title; page views kept under about 2,000 tokens.
- **Model:** Q4 GGUF, 8k-16k context. First pick Qwen3.5-9B (about 5.5 GB), second pick Gemma 4 12B, fast fallback Gemma 4 E4B. Model names and sizes are estimates to confirm before Day 1.

## Downloads and verification

1. **Allowlist:** every request is intercepted with `context.route`; anything outside the active source profile is aborted.
2. **Pop-ups:** close any tab the model did not request; ad/tracker domain blocklist in the same handler.
3. **Quarantine:** separate folder, never opened or executed, unprivileged user, container if possible.
4. **Type and size:** allowed extensions only, file-signature check, per-item size range.
5. **Cryptographic check (strongest):** fetch the distro's `SHA256SUMS` (and signature) from the same allowlisted site; optional per-item sha256 override.
6. **Title match:** fuzzy match filename and link text against the requested title; the model must cite the link it clicked.
7. **ClamAV** on every file as a secondary check.
8. **Outcome:** verified files go to the library with a JSON record (URL, hash, time, checks); everything else goes to the review queue.

Playwright deletes downloads when the browser context closes, so each file is saved out with `save_as` first.

## Site playbooks (learning without training)

The model does not learn; the harness remembers for it. Notes are stored in SQLite keyed by domain and loaded into the prompt when a page on that domain opens.

- **Site notes** and **global notes**, added through the web page. Auto-proposed notes need your approval before they are saved.
- **Replayable paths:** the click sequence that worked is tried first next time; the model is called only if it breaks.
- **Limits:** notes are prompt text and path hints only. They cannot widen the allowlist or skip verification.

## Front end

One FastAPI service, one HTML page, SQLite. No Node build.

- Source profiles (named sets of allowed domains)
- Jobs (paste titles, optional hint URL, size range, sha256)
- Progress table: queued, searching, downloading, verified, needs review
- Review queue: accept, retry, discard
- Notes editor

Job CSV format:

```csv
title,hint_url,min_mb,max_mb,sha256
Debian 12 netinst amd64,https://cdimage.debian.org/,300,800,
Some dataset v2,,50,5000,
```

## Self-contained packaging (goal)

Yes, this is feasible: everything the tool needs can live inside one folder with no system-wide installs. The plan is a `setup` script that populates the folder once, after which the tool runs with no further downloads.

```
Auto-Downloader\
  SPECS.md  README.md
  setup.ps1                 one-time bootstrap (downloads the pieces below)
  run.ps1                   starts model server + web app
  app\                      Python source (harness, FastAPI, verify)
  runtime\
    python\                 embeddable Python + wheels (no system Python)
    llama.cpp\              prebuilt Windows CPU binaries (llama-server.exe)
    browsers\               Playwright's bundled Chromium (PLAYWRIGHT_BROWSERS_PATH)
    clamav\                 portable ClamAV + signature database
  models\                   GGUF model file(s)
  data\                     SQLite database, logs, settings
```

Design points:

- **Portable Python:** the official embeddable distribution plus a local `site-packages`, so the system Python (currently only the Microsoft Store stub) is not needed.
- **Browser:** set `PLAYWRIGHT_BROWSERS_PATH` to `runtime\browsers` so Chromium stays inside the folder.
- **ClamAV:** the Windows build run from its own folder; `freshclam` keeps `runtime\clamav\db` updated. This is the one component that needs the network after setup (to refresh signatures).
- **Config:** all paths relative to the repo root, except the downloads root (`D:\Auto-Downloads`), which is a single setting.
- **Large files are not committed:** `runtime\`, `models\`, and `data\` are git-ignored; `setup.ps1` recreates them. The folder can also be copied as a whole to another Windows machine.
- **Offline use:** after setup, the only network traffic is to the allowlisted sites (and ClamAV signature updates, which can be turned off).

Caveat: the repo currently lives under OneDrive, which would try to sync multi-GB runtime and model files. Either move the working copy outside OneDrive or exclude `runtime\`, `models\`, and `data\` from sync.

## Target hardware

Dell OptiPlex 5090 Micro, checked 2026-11-30:

| | |
|---|---|
| CPU | Intel Core i7-10700T, 8 cores / 16 threads, 35 W |
| RAM | 15.7 GB (two DDR4 slots, up to 64 GB) |
| GPU | Intel UHD 630 (CPU-only inference) |
| Disk | C: about 170 GB free; D: about 3.4 TB free |

**Measured (Day 1, 2026-11-30):** llama.cpp b12859 (CPU, AVX2 backend), Qwen3.5-9B Q4_K_M (5.28 GiB, `unsloth/Qwen3.5-9B-GGUF`), `llama-bench`:

| Threads | Prompt (pp512) | Generation (tg) |
|---|---|---|
| 4 | 26.9 tok/s | 3.6 tok/s |
| 6 | 33.0 tok/s | 3.8 tok/s |
| 8 | 33.8 tok/s (pp2048: 36.4) | 3.8 tok/s |
| 12 | 36.2 tok/s | 3.7 tok/s |
| 16 | 38.8 tok/s | 3.5 tok/s |

Generation is memory-bandwidth bound, so more threads do not help it; 8 threads is the best balance. A 2,000-token page view takes about 55 s to read, and a short JSON reply of about 30 tokens takes about 8 s, so roughly 1 minute per model step. Generation is at the low end of the earlier estimate; prompt reading is in range. Use a small context and short replies.

**Gemma 4 E4B** (Q4_K_M, 4.62 GiB, 7.52 B params incl. embeddings, `unsloth/gemma-4-E4B-it-GGUF`), 8 threads:

| Model | Prompt (pp512) | Prompt (pp2048) | Generation |
|---|---|---|---|
| Qwen3.5-9B | 33.8 tok/s | 36.4 tok/s | 3.8 tok/s |
| Gemma 4 E4B | 128.5 tok/s | 107.2 tok/s | 6.4 tok/s |

E4B is about 3x faster at reading and 1.7x faster at generating: a 2,000-token page view takes about 19 s and a 30-token reply about 5 s, so roughly 25 s per step versus about 1 minute for the 9B. Whether it picks links as reliably is untested; that is the Day 3-5 twenty-title test.

Earlier expectation: the 9B model fits (about 12-13 GB total in use). Rough estimate, to be measured: 4-7 tok/s generating, 30-50 tok/s prompt reading, a few minutes per title. Run llama.cpp with 8 threads (physical cores) to limit throttling. The 26B MoE needs 32 GB RAM.

## Build plan

1. **Day 1:** llama.cpp + Qwen3.5-9B Q4; measure tokens per second on the Dell.
2. **Days 2-3:** Playwright loop with allowlist route handler, download capture, checksum check; test on one distro mirror.
3. **Days 4-5:** numbered-link prompt with schema-constrained replies; run twenty real titles and record the hit rate.
4. **Week 2:** ClamAV, review queue, web page, saved source profiles; self-contained `setup.ps1` / `run.ps1`.
5. **After that:** site playbooks, replayable paths, ad-blocker extension test (extensions in headless mode are unverified).

## Risks

- **Wrong file chosen:** hashes where available, title and size checks elsewhere, review queue.
- **JavaScript-hidden links or captchas:** give up and queue; never defeat captchas.
- **Stalled huge downloads:** per-file timeouts, resume, disk quota on quarantine.
- **Small-model drift:** fresh conversation per title, short page views.
- **Pop-up chains through allowlisted ad hosts:** keep the blocklist current, log blocked requests.
- **Bad playbook notes:** approval required before any auto-proposed note is saved.
- **Windows vs. spec wording:** the spec mentions a virtual display and an OS package manager; on Windows use the ClamAV Windows build and test the ad-blocker approach separately.
