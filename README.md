# Auto-Downloader

An unattended file fetcher for Windows. You give it a list of **titles** and, optionally, the **websites it may use**. A small
language model running on your own computer (CPU only, no cloud, no account) browses those sites, picks the right download link,
and the program downloads it, checks it, and files it. Anything it cannot verify waits in a **review queue** for you.

![Auto-Downloader: source profiles, job entry, teaching a site, review queue and the live browser panel](docs/screenshot.png)

*The screenshot uses example data. The right-hand panel is the live browser: the page the model is looking at, and what it decided.*

Accuracy and safety come before speed. It is built to run for hours without supervision, and it never trusts the model with
anything beyond "pick link number N".

## What it does

- **Finds files by title.** Type `Alpine virt 3.24.4 x86_64` or `Debian 13.8.0 netinst amd64`; the model reads a numbered list of
  links from the site, opens folders if needed, and picks the file. Code, not the model, builds the list and enforces every rule.
- **Limits where it goes.** A *source profile* is a list of allowed domains. Every request the browser makes outside that list is
  blocked. A built-in **Any site (web search)** profile removes the limit and starts from a web search; its results always go to review.
- **Verifies every file.** Extension, size range, file signature, title match, SHA-256 (against the site's checksum file or one you
  supply) and a ClamAV scan. Pass: the file goes to the library with a JSON record. Anything else: the review queue, with the reason.
- **Learns a site from one example.** *Teach a site* remembers a site's search-results address and where its files live, then reuses
  that for other titles. Teaching can also start from a finished job (the **Teach** button).
- **Shows its work.** The **Show browser** panel (right side, resizable) shows each page the model opens, the address, and a log of
  its decisions.
- **Protects your disk.** A watchdog cancels downloads that stall, grow past the size limit, run too long, or would fill the drive.

## Download and install

**[Download the latest installer from the Releases page](https://github.com/DexterLagan/Auto-Downloader/releases/latest)**
(the `...-setup.exe` file; the `.sha256` file next to it lets you check the download).

1. Run the setup `.exe`. It installs for the current user only (no administrator prompt), adds a Start menu
   entry, and offers **Run Auto-Downloader** on the last page.
2. On first launch the app downloads what it needs and shows progress. Downloads resume if interrupted and are checked before use.

   | Piece | Size | Source | Check |
   |---|---|---|---|
   | llama.cpp (CPU build, pinned) | small | ggml-org GitHub release | pinned SHA-256 |
   | Gemma 4 E4B model (Q4_K_M) | 4.6 GiB | Hugging Face `unsloth/gemma-4-E4B-it-GGUF` | pinned SHA-256 |
   | ClamAV (portable) and signatures | about 110 MB | Cisco-Talos release, then `freshclam` | release SHA-256; ClamAV's own signature check |
   | Chromium | a few hundred MB | `playwright install chromium` | Playwright's own |

3. After that it works offline, apart from the sites you ask it to visit and ClamAV signature refreshes (every 24 hours).

The installer is unsigned, so Windows SmartScreen will warn on first run ("More info", then "Run anyway").
Installed data lives in `%LOCALAPPDATA%\Auto-Downloader`. The uninstaller removes it only if you tick *Delete the application data*,
and never touches your downloads.

**Requirements:** Windows 10 or 11 (x64), enough free RAM for a 4.6 GiB model while it is loaded (a 16 GB machine is comfortable), and roughly
6 GB of disk for the app data plus room for your downloads. No GPU needed. Tested on a Core i7-10700T with 16 GB.

## Using it

### 1. Pick where it may go

Under **Source profiles**, create a profile: a name and a list of domains, one per line (host names only; subdomains are included).
Use **Edit** on a profile to change its name or domain list later. Or leave the job on **Any site (web search)**.

### 2. Queue jobs

Under **Add jobs**, choose a profile and paste titles, one per line. Be specific: include the version, edition and architecture, and
enough context to name the product (`ChaOS TrimUI Brick custom firmware installer`, not `ChaOS`). For more control, paste CSV with a header:

```csv
title,hint_url,min_mb,max_mb,sha256
Debian 12 netinst amd64,https://cdimage.debian.org/,300,800,
Some dataset v2,,50,5000,
```

- `hint_url`: start on this page instead of searching (must be inside the profile).
- `min_mb`, `max_mb`: reject files outside this size range.
- `sha256`: a hash you trust; it overrides the site's checksum file.

### 3. Watch, then review

Jobs move through *queued, searching, downloading, verifying* and end as **verified** (in the library) or **needs review**.
Open **Show browser** to follow along. In the review queue you can **Accept** (move the file to the library), **Retry**, or **Discard**
(deletes the file). Review reasons are plain: no checksum published, hash mismatch, title looks different, virus scan failed, or
"opened a web page, not a file".

To tidy up: **Discard all** (next to *Review queue*) discards every job waiting for review and deletes their files; **Clear queue**
(next to *All jobs*) removes jobs that have not started yet (a job already running is not stopped); **Clear discarded** removes the
discarded jobs from the list. Verified jobs are never touched by these buttons. Each asks for confirmation first.

### Research assistant: a chat that builds the list

When you do not have titles yet, describe the project in the **Research assistant** panel: *"I need software-defined radio tools for
Windows: a receiver app, the RTL-SDR drivers and GNU Radio."* The model searches the web, opens pages (watch it in **Show browser**),
and adds what fits to **the list**: a name, an address and a one-line reason. You can keep talking to it ("add Zadig, drop SDR++"),
edit or remove entries, tick the ones you want, and add your own.

When the list looks right, **Queue the ticked entries** turns each entry into a job on the *Any site* profile: an entry with an
address starts on that page and looks for the file there; an entry without one is searched for by name. Results wait in the review
queue as usual. The assistant cannot download anything and can only add links it was actually shown; the button is yours.

It works best with **OpenRouter** selected (the search itself uses OpenRouter's web search, about a cent per search, and each model
step takes about a second). With the local model it falls back to reading a search page in the browser, which is slower and less
reliable. The conversation and list are kept between launches; **New project** clears them. If your request names no subject
(*"I need some good tools"*), the assistant asks what you want before it searches.

**Layout.** The assistant sits in a column on the left (about a third of the window; drag the divider to resize, the width is
remembered) and stays in view while you scroll. The live browser is on the right, directly under the title, with the queue controls,
profiles, settings, review queue and job list below it, so you can chat while watching the browser and still use the controls.

### 4. Teach it a site

If a site needs a particular search address or keeps its files in a particular place, show it once:

- **Manual:** under **Teach a site**, paste a search-results address (with the words you searched), and/or the address of one file you
  want from that site.
- **From a job:** press **Teach** on a job that picked the right file. It remembers the site's search address and the file's location.

Later jobs for that site open the taught search address directly and rank links that look like your example file higher.
Taught sites are listed under the form; **Forget** removes one. Teaching never widens a profile's domain list or skips verification.

### How a search runs (patience and politeness)

A title is not a single attempt. The program keeps trying for up to **30 minutes per title** (changeable in Settings):

1. **Search words, from a rule-based ladder.** The full title, the title without filler words (ROM, ISO, download, free), and the
   title without the platform (PS2, Xbox, Windows, x64). For a site's own search the platform-free words go **first**: site searches
   match names only, and the console is a separate column (`Sims 2 Xbox` finds nothing on vimm.net, `Sims 2` finds every console).
   The model then picks the right console from the result's table row, which it is shown. For *Any site* web search the full title
   goes first. The model adds a few ideas of its own and, if all fail, is asked for fresh words that avoid the ones already tried
   (up to three rounds).
2. **One site at a time.** If a results page does not mention the title at all, the program moves on to the next words instead of
   letting the model guess. A site with no search box is browsed once, and once a site has given real results for a name, other
   variants of the same name are not searched there again.
   When the model picks an item whose own page has no file link (the download is a button or form), the search stops there and
   the job goes to review with that page's address, instead of wandering through the site's menus.
3. **Retries.** A site that errors or times out gets a second try later. If a pick leads to a web page rather than a file, that link is
   set aside and the search goes on elsewhere.
4. **One at a time, with pauses.** Only one search or download runs at a time, and a **60-second pause** separates one search from the
   next and one job from the next. Some sites allow one download per IP address and refuse the next until the first has finished;
   this keeps the tool well inside that.

If time runs out, the job goes to review and lists the words it tried. Every attempt shows in the live browser panel.

### Choosing the model: local or OpenRouter

By default the model is Gemma 4 E4B running on your PC: private, but about 25 seconds per step (about 6 tokens/s writing, 90
tokens/s reading, on an 8-core i7-10700T with 16 GB). A larger local model is not worth it on that hardware: Gemma 4 12B (Q4_K_M,
6.6 GB) measured 2.6 tokens/s writing and about 80 seconds per step, three times slower, with no better picks on an 11-prompt test.
The app falls back to the local model if OpenRouter is selected but no key is saved. In **Settings**, you can switch to
**OpenRouter** instead and pick any model from its list (the selector shows context size and price; type to search). A step then
takes about a second, and a whole search costs a fraction of a cent. Paste your OpenRouter key under **Save key**; it is stored in
the app's data folder (`data\openrouter.key`), never shown on the page, and never part of the repository. You can also set the
`OPENROUTER_API_KEY` environment variable.

**What leaves your PC with OpenRouter:** the title you searched for, and the page titles and link lists the model reads, go to
OpenRouter and the model's provider. Downloaded files never do. Switch back to *Local* to keep everything on your machine.

### Settings

Downloads folder, largest file allowed, how many minutes without data before a download is cancelled, how long one title may keep
trying (default 30 minutes), and the pause between searches and jobs (default 60 seconds). Limits apply to the next
download; a new folder applies after restarting the app. Default folder: `D:\Auto-Downloads` if you have a D: drive, otherwise
`Downloads\Auto-Downloads`. Inside it: `quarantine\` (never opened), `library\` (verified, each file with a JSON record), `review\`.

## What it will not do

- **Click through countdowns, buttons, forms or bot checks.** Many ROM, "free download" and file-locker sites hide the real file behind
  these. When a pick leads to a page instead of a file, the job goes to review with the page address, so you can finish it by hand.
  Solving or bypassing CAPTCHAs is out of scope on purpose.
- **Handle login or paywalled sites**, torrents, or documents. It is aimed at ISO images, firmware, installers and data files.
- **Guess what a vague title means.** Web search is only as good as the words you give it: "ChaOS" alone returns a design-software
  company. Use more words, a profile limited to the right domains, a hint URL, or **Teach**.
- **Resume a cancelled download.** A retry starts over.

## How it stays safe

The model never leaves the allowlist and never runs anything. It sees a numbered link list that code built (sort links, parent
folders and checksum files already removed) and answers with JSON: *download N*, *open N*, or *give up*. Page text is treated as
untrusted data. Specifically:

- Every browser request is checked against the profile; other hosts, ad/tracker domains and private network addresses are blocked
  (including in *Any site* mode). Redirects on checksum fetches are followed by hand so each hop is checked.
- Pop-ups the model did not ask for are closed. Files are saved to a private quarantine folder first and never opened or executed.
- Verification fails closed: a scan error, missing signature database or timeout sends the file to review.
- *Any site* results always go to review, even when every check passes.
- The page is bound to `127.0.0.1` with a per-launch secret; foreign `Host` headers and cross-site writes are refused.

## Build it yourself

Needs Rust with the MSVC build tools, and `cargo install tauri-cli --version "^2"`.

```powershell
scripts\build-bundle.ps1          # embedded Python 3.13 + packages + app\  ->  src-tauri\bundle\
cd src-tauri
cargo tauri build                 # -> src-tauri\target\release\bundle\nsis\ (the setup .exe, about 41 MB)
```

**Releasing:** push a tag such as `v0.1.0`. `.github/workflows/release.yml` builds the installer on GitHub (about 25 minutes), sets the
app version from the tag, and attaches the setup `.exe` and its SHA-256 file to a **draft** release. Open the
[Releases page](https://github.com/DexterLagan/Auto-Downloader/releases), check the draft, and publish it.

**Run from source** (without the desktop shell): populate `runtime\`, `models\` and `data\` (the installed app's folder works), then
`.\run.ps1` and open http://127.0.0.1:8800.

**Tests:** `runtime\python\python.exe -m app.test_day2` (allowlist, verification, a live mirror run) and `-m app.test_watchdog`
(stall, huge file and oversize downloads against a local server). Set `AUTODL_REAL_HOME` and `PLAYWRIGHT_BROWSERS_PATH` for the watchdog test.

## How it is put together

```
Titles + source profile
   -> worker (one job at a time)  <->  llama.cpp server (Gemma 4 E4B) picks link N
   -> Playwright Chromium (allowlist enforced on every request)
   -> quarantine -> verify (type, size, signature, title, SHA-256, ClamAV)
        pass -> library + JSON record        fail -> review queue
```

| Part | Where |
|---|---|
| Desktop shell, first-run setup, installer | `src-tauri/` (Rust, Tauri v2) |
| Engine: worker, chooser, browser session, verification, store | `app/` (Python, FastAPI, Playwright) |
| The page | `app/index.html` (one file, no build step) |
| Design notes | [SPECS.md](SPECS.md) |
| Benchmarks, test results and decisions, in order | [docs/DEVLOG.md](docs/DEVLOG.md) |

Measured on the target machine: Gemma 4 E4B reads about 110-130 tokens/s and writes about 6 tokens/s, so a model step takes roughly
25 seconds. Against the Alpine, Debian, Arch, Ubuntu, FreeBSD, Rocky, OpenBSD and GNU mirrors it chose correctly in 31 of 34 cases
(including titles that do not exist, which it correctly gave up on). Clean mirrors are easier than real-world sites; see the dev log.

## Status and known gaps

Working end to end: installer and first-run setup, profiles (create, edit, delete), any-site web search, on-site search, taught sites,
live browser view, verification, review queue, watchdog and settings.

The release workflow builds the installer on GitHub (tags `v0.1.0` to `v0.2.0` so far), and the installer it built for `v0.1.2` has
been installed and run. Searching hard, ad-heavy ROM sites is still a work in progress: the tool now finds the right item page on
sites such as vimm.net, but the final download button there is for you to press.

Not done or not verified: the installer is unsigned; ClamAV detection of a real infection was not
exercised (Windows Defender removes the test file first; the fail-closed path is proven); the ClamAV archive's Cisco signature is not
checked; sites that need clicks, countdowns or bot checks are out of reach by design; there is no login or multi-user support.

## Which version am I running?

The window title bar shows it: `Auto-Downloader v0.2.0`. Compare it with the number on the
[Releases page](https://github.com/DexterLagan/Auto-Downloader/releases/latest). The page also shows a build stamp (date and time of the code).

## License

Apache License 2.0, see [LICENSE](LICENSE). The program downloads other software on first run, each under its own terms: llama.cpp
(MIT), the Gemma 4 model (Google's Gemma terms), ClamAV (GPL v2) and Chromium via Playwright. None of them is bundled in the installer.
