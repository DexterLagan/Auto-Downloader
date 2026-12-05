# Auto-Downloader: development log

An unattended, offline-first file fetcher. Give it a list of **titles** and a list of **allowed websites**; a small local LLM (CPU-only) finds the right download link on those sites, the harness downloads it through normal HTTP, verifies it, and queues anything it cannot verify for human review.

Accuracy and safety matter more than speed. It is designed to run for hours or days without supervision.

> Full design: see [SPECS.md](../SPECS.md) (kept in the repo as the reference). This README summarises it and records the decisions made since.

## Status

Day 1 to Day 3 and Week 2 are done: benchmarks, harness core, model-driven link choice, ClamAV, job store, worker and web page. Still open: playbooks, download watchdog, one-command setup. Feasibility on the target machine was checked on 2026-11-30 (see [Target hardware](#target-hardware)).

### Week 2 result (2026-12-01): ClamAV, store, worker, web page

Run it: `.\run.ps1`, then open http://127.0.0.1:8800 (local only).

| Piece | What it does |
|---|---|
| `runtime\clamav\` | Portable ClamAV 1.5.5 (Windows x64 zip) with its own `freshclam.conf`; signatures (about 110 MB) are in `runtime\clamav\db`. Refresh with `runtime\clamav\freshclam.exe --config-file=runtime\clamav\freshclam.conf`. |
| `app\verify.py` | `clamscan` is now a real check on every file. It fails closed: infected, scan error, timeout, or missing database all mean "fail" and the file goes to review. |
| `app\store.py` | SQLite (`data\autodl.db`): source profiles (named domain sets) and jobs with status queued / searching / downloading / verifying / verified / needs review / discarded, plus reason and details. Jobs left mid-flight by a crash are re-queued at start-up. |
| `app\worker.py` | One job at a time: model finds the link, download to quarantine, verify, file in library or review. Starts `llama-server` on the first job and stops it after 10 idle minutes. Review actions: accept (moves the file to the library), retry, discard (deletes the file). |
| `app\web.py`, `app\index.html` | FastAPI plus one HTML page: profile editor, job entry (titles one per line, or CSV `title,hint_url,min_mb,max_mb,sha256`), progress table, review queue. No Node, no build step. |

Safety of the page itself: bound to 127.0.0.1; requests with a foreign `Host` header are refused (DNS rebinding); every write needs an `X-AutoDL` header, which other websites cannot send (cross-site writes); profile domains must be bare host names; accept and discard only touch files inside the review folder.

Tested end to end on the Alpine mirror with three jobs: (1) `Alpine virt 3.24.4 x86_64` with a size range went to the library with all checks passing including ClamAV; (2) `Windows 11 ISO` was not found, so it went to the review queue with the model's reason; (3) a job with a deliberately wrong sha256 downloaded the file, failed the hash check, and landed in the review folder with the mismatch as the reason, then discard removed the file. Accept was tested on a stand-in file, and an accept pointing outside the review folder was refused. Default model is Gemma 4 E4B (`AUTODL_MODEL` overrides).

Not done or not verified:
- ClamAV detection of an actual infection was not exercised: Windows Defender removed the EICAR test file before ClamAV could open it (which `clamscan` reported as a scan error, so the fail-closed path is proven, not the "infected" path).
- No download watchdog yet: a stalled huge download has no per-file timeout or resume, and there is no disk quota on quarantine.
- No checksum-less approval flow beyond "accept" in the review queue; no authentication on the page (relies on being local-only).
- `setup.ps1` (one-command bootstrap of `runtime\` and `models\`) is not written; the pieces were installed by hand this week.
- Site playbooks, replayable paths and the ad-blocker extension test are still to do.
### Day 3 result (2026-12-01): model picks the link

`app\llm.py` starts `llama-server` and forces each reply into a JSON schema (`action` = download / open / give_up, `link` = number, short `reason`; thinking off, temperature 0, fresh conversation per step). `app\chooser.py` builds the numbered list: the code first drops sort links, links up the folder tree, and checksum/signature/torrent files, ranks the rest by title-token overlap (at most 60 shown; for titles with no version, equal matches are ordered newest final release first), then the model chooses; up to 4 steps. Dry run: the chosen link is recorded, nothing is downloaded. Cases are in `app\day3_cases.py`, per-case traces in `results\day3-*-v3.json` (`-v3` = after the chooser fixes and the retry logic below; first-pass results are in `results\day3-e4b.json` and `day3-qwen9b.json`).

- **First 20 cases** (Debian, Alpine, Arch, Ubuntu): used to find the failures and design the fixes.
- **Held-out 14 cases** (FreeBSD, GNU via mirrors.kernel.org, Rocky, OpenBSD; written after the fixes were designed): the honest generalisation test. Includes 2 titles that do not exist and should be given up.

| Model | First 20 | Held-out 14 | Total | Time for 34 cases |
|---|---|---|---|---|
| Gemma 4 E4B | 20/20 | 11/14 | **31/34** | 17 min (12-80 s per case) |
| Qwen3.5-9B | 13/20 (6 lost to site errors) | 12/14 | **25/34**, i.e. 25/28 of the cases that ran | 32 min (20-80 s per case) |

Before the fixes, on the first 20 only: E4B 19/20, 9B 18/20.

**Real misses**
- *GNU bash 5.3* (both models): the right file `bash-5.3.tar.gz` was in the list (5th of 60) but both models picked a different, older file (`bash-5.2-rc3` / `bash-5.2.32`), and the 9B's stated reason did not match its number. Long lists hurt; a shorter list (about 25) is the obvious next experiment.
- *Rocky 9.9 minimal* (both models): picked the dated build `Rocky-9.9-20261112.0-x86_64-minimal.iso` instead of the undated alias. Arguably ambiguous; the answer key was left as written and the cases count as misses.
- *OpenBSD "USB image"* (E4B): chose `install79.iso` instead of `install79.img`; the 9B got it right.
- *Debian live "standard"* (9B): gave up although the file was listed.
- Every give-up title was handled correctly by both models, as were all the multi-folder paths (Arch, Ubuntu, FreeBSD, OpenBSD) except as listed.

**Site problems found (these matter more than model quality)**
- `cdimage.debian.org` intermittently returns HTTP 500 with a blank page, and the live-ISO listing stayed down for over an hour. All 6 of the 9B's lost cases are this (the retry logic gave up after about 90 s of back-off, and later reruns failed too). E4B's run happened to hit it less. The real tool must treat this as "site unavailable, retry later" and keep the job queued, not as a miss.
- `ftp.gnu.org` closes every Chromium connection (ERR_CONNECTION_CLOSED) although plain HTTP clients work; a changed user agent, HTTP/2 off and TLS flags did not help. The GNU cases use `mirrors.kernel.org/gnu/` instead.
- Mirrors publish new releases mid-test (Alpine 3.24.4 appeared during Day 3), so answer keys go stale; the unversioned "latest" titles need a fresh key each run.

**Caveats:** clean mirrors with predictable file names, 34 cases, one run each; differences of 1-2 cases are noise. The code-side ranking puts good matches near the top, so real sites will be harder. E4B is the better default: as accurate here and about twice as fast.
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



## Desktop shell (Tauri v2)

`src-tauri/` is a small Rust/Tauri shell that starts the Python engine (`python -m app.web`) on a random localhost
port with a per-launch secret, then shows its page in a native window. Engine and everything it launches (llama-server,
Chromium, ClamAV) sit in a Windows job object, so they exit with the window. Only one instance can run.

Developer run (needs Rust + MSVC build tools; `cargo install tauri-cli --version "^2"` for bundling):

    $env:AUTODL_HOME = (Get-Location)      # where runtime\, models\ and data\ live (installed: %LOCALAPPDATA%\Auto-Downloader)
    cd src-tauri; cargo run

### First-run setup (`src-tauri/src/setup.rs`)

On every launch the shell checks for what the engine needs and fetches only what is missing. The splash page shows
progress; downloads resume from a `.part` file and are checked before use.

| Piece | Source | Check |
|---|---|---|
| llama.cpp b12859 (pinned, the tested build) | ggml-org GitHub release | pinned sha256 |
| Gemma 4 E4B Q4_K_M (4.6 GiB) | Hugging Face `unsloth/gemma-4-E4B-it-GGUF` | pinned sha256 |
| ClamAV (latest Windows x64) | Cisco-Talos GitHub release, looked up at install time | sha256 from the release API |
| Virus signatures | `freshclam`, refreshed when older than 24 h | ClamAV's own signature check |
| Chromium | `playwright install chromium` | Playwright's own |

Tested from an empty folder (clean `AUTODL_HOME`): all five steps completed, a killed model download resumed from where it
stopped, the engine started and the window moved to the page. Note: the ClamAV zip hash comes from the same GitHub release,
so it guards against corruption but not a compromised release; verifying Cisco's `.sig` is still open.

### Installer and releases

    scripts\build-bundle.ps1        # embedded Python 3.13.17 + packages + app\  ->  src-tauri\bundle\ (146 MB)
    cd src-tauri; cargo tauri build # -> target\release\bundle\nsis\Auto-Downloader_<version>_x64-setup.exe (about 41 MB)

The NSIS installer installs for the current user only (no admin prompt, `%LOCALAPPDATA%\Programs\Auto-Downloader`),
adds a Start menu entry and shows the standard "Run Auto-Downloader" checkbox on its last page; that first launch does the
downloads above. The 41 MB installer holds only the shell, Python and `app\`; the model, ClamAV and Chromium come on first run.
Data (model, ClamAV, Chromium, job database) lives in `%LOCALAPPDATA%\Auto-Downloader`, and the uninstaller removes it only
if "Delete the application data" is ticked. The downloads folder is never touched.
`.github/workflows/release.yml` builds the same installer when a `v*` tag is pushed and attaches it to a draft release with a sha256 file.

Tested locally: silent install to a folder, launch of the installed exe (bundled Python served the page), silent uninstall
(files, Start menu entry and uninstall registration removed). Not tested: the wizard pages by eye (the generated script does
include the finish-page run checkbox), the GitHub Actions workflow (not yet run), and an install on a machine without this setup.
Installers are unsigned, so Windows SmartScreen will warn on first run.



### Download watchdog and settings

`Session.download` now runs a watchdog thread beside every download. Chromium writes into a private per-job temp folder, and the
watchdog measures it every 2 s. It cancels the download (job goes to the review queue with the reason) when: no data arrives for
the stall time (default 3 min), the file passes the size limit (default 40 GB, or the job's `max_mb` plus 5 %), the transfer
exceeds 6 h, or the quarantine drive would drop below 2 GB free. Cancelling kills only Chromium (Playwright's API is single-thread,
so the watchdog never calls it); partial files are deleted. A file that finishes between two checks is size-checked afterwards.
`python -m app.test_watchdog` tests all of this against a local server (small file, stall, huge file, oversize): all pass.
Not possible with this approach: resuming a cancelled download (Playwright cannot resume); a retry starts over.

The page has a Settings section (`data\settings.json`): downloads folder, largest file, stall minutes. Limits apply to the next
download; a changed folder applies after restarting the app (it is read once at start-up). The old default of always `D:\Auto-Downloads`
is now: `D:\Auto-Downloads` if a D: drive exists, otherwise `Downloads\Auto-Downloads`.

