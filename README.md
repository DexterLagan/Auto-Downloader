# Auto-Downloader

An unattended file fetcher for Windows. You give it a list of **titles** and, optionally, the **websites it may use**. A small
language model running on your own computer (by default CPU only, no cloud, no account; an optional OpenRouter setting trades privacy
for speed) browses those sites, picks the right download link, and the program downloads it, checks it, and files it. Anything it
cannot verify waits in a **review queue** for you. A **research assistant** chat can also find the pages for you, and any page can be
saved as a PDF or a single HTML file.

![Auto-Downloader: the research assistant chat on the left, the live browser on the right, controls below](docs/screenshot.png)

*An illustrative conversation (the chat and list were prepared for this picture, the page is a real one). Left: the research
assistant and the list it builds. Right: the live browser, showing the page the model is looking at and what it decided. Below: the
source profiles, job entry, review queue and job list.*

Accuracy and safety come before speed. It is built to run for hours without supervision, and it never trusts the model with
anything beyond "pick link number N".

## Minimum system requirements

**No graphics card (GPU) is needed.** Everything runs on an ordinary CPU. If there is a suitable card, it can be used.

- **System:** Windows 10 or 11, 64-bit. No administrator rights are needed to install.
- **Processor:** any modern x64 CPU. It was built and measured on an 8-core Core i7-10700T (a 2020 desktop chip, no GPU used).
- **Memory:** 16 GB is comfortable with the default local model (about 4.6 GB while loaded, plus the browser). With **OpenRouter**
  selected the local model is not loaded at all, so memory use is mainly the browser.
- **Disk:** about 7 GB for the app, its model and its tools after first-run setup, plus room for what you download.
- **Internet:** needed for the sites you ask it to visit and for first-run setup (it downloads the model, ClamAV and Chromium once).

**Two ways to run the model, your choice in Settings:**

| | Local (default) | OpenRouter (optional) |
|---|---|---|
| Where the model runs | On your PC: processor, or graphics card if there is one | In the cloud, with your own OpenRouter key |
| Needs a GPU | No | No |
| Speed (measured) | About 25 seconds per step, so a search takes minutes | About 1 second per step |
| Cost | Free | A fraction of a cent per search |
| Privacy | Nothing leaves your PC except the sites you visit | The page titles and link lists the model reads go to OpenRouter and the model's provider; downloaded files never do |

**A graphics card is used when there is one** (from v0.4.0, not yet tried on a real card: see [GPU and larger models](#gpu-and-larger-models)).
OpenRouter runs the model on its own servers, so your hardware does not matter for it.

A slower PC just means slower steps, not a different program. If yours is slow or short on memory, switch to OpenRouter: see
[Choosing the model](#choosing-the-model-local-or-openrouter).

## What it does

- **Finds files by title.** Type `Alpine virt 3.24.4 x86_64` or `Debian 13.8.0 netinst amd64`; the model reads a numbered list of
  links from the site, opens folders if needed, and picks the file. Code, not the model, builds the list and enforces every rule.
- **Limits where it goes.** A *source profile* is a list of allowed domains. Every request the browser makes outside that list is
  blocked. A built-in **Any site (web search)** profile removes the limit and starts from a web search; its results always go to review.
- **Verifies every file.** Extension, size range, file signature, title match, SHA-256 (against the site's checksum file or one you
  supply) and a ClamAV scan. Pass: the file goes to the library with a JSON record. Anything else: the review queue, with the reason.
- **Learns a site from one example.** *Teach a site* remembers a site's search-results address and where its files live, then reuses
  that for other titles. Teaching can also start from a finished job (the **Teach** button).
- **Shows its work.** The live browser (top right, always visible; **Hide browser** collapses it) shows each page the model opens,
  the address, and a log of its decisions.
- **Researches with you.** The chat on the left searches the web, opens pages and builds a list of pages and files for a project;
  you tick the entries and queue them. It cannot download anything itself.
- **Saves pages.** Any web page can be saved as a PDF and/or one self-contained, script-free HTML file.
- **Local or cloud model.** The local Gemma model is the default; OpenRouter (with a model selector) is optional and much faster.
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

**Requirements:** see [Minimum system requirements](#minimum-system-requirements) above. No GPU is needed. Tested on a Core i7-10700T
with 16 GB.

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

### Saving web pages (PDF and HTML)

A job can save a **web page** instead of downloading a file. Under **Add jobs**, change *What to do* to *Save web pages as PDF*,
*as one HTML file*, or *as PDF and HTML*, then put one address per line. (In CSV, add a `save` column with `pdf`, `html` or `both`.)
In the research list, the selector next to **Queue the ticked entries** does the same for the ticked entries that have an address.

- **PDF** is Chromium's own print-to-PDF of the page as it looks on screen, backgrounds included.
- **HTML** is one self-contained file: the page after its scripts ran, with stylesheets, images and fonts inlined, so it opens offline
  with zero web requests. Every script, frame and plug-in is removed and the file carries a policy that blocks scripts, so opening it
  later cannot run anything. Links keep pointing at the real pages. An image over 8 MB, or past 60 MB in total, stays a link.
- The page loads inside the same browser session as downloads, so the profile's domain list applies, and a **bot check page is never
  bypassed**: the job goes to review saying so. An address that is a file rather than a page also goes to review.
- Saved files are checked like downloads (type, size, file header, SHA-256 recorded, ClamAV; the HTML must contain no script). A page
  has no published checksum, so passing those checks files it in the **library**; a failure sends it to **review**.
  Both formats use the page's title as the file name.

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

### GPU and larger models

*New in v0.4.0.*

At model start the app looks at the processor, memory and graphics cards. **Settings** shows what it found and what it will try.

| Card found | llama.cpp build tried, in order |
|---|---|
| NVIDIA, 3.5 GB or more, driver 580+ | CUDA 13.5, Vulkan, CPU |
| NVIDIA, 3.5 GB or more, driver 551 to 579 | CUDA 12.4, Vulkan, CPU |
| AMD or Intel Arc with 3.5 GB or more of its own memory | Vulkan, CPU |
| Integrated graphics only, or none | CPU |

A GPU build is downloaded the first time it is needed (about 40 MB for Vulkan, about 700 MB for CUDA), checked against a pinned
SHA-256 and kept. If it sees no card, cannot load the model, or crashes while answering, the app drops to the next one and says why in
the top bar. **Run the local model on** can force the processor, or try integrated graphics.

**Larger model (optional): Swift Qwen4 35B-A3B** (Q4_K_M, 35.2 GB), a third-party "thinks less" variant of Qwen4 by UkisAI. Choose it
under **Local model** and press **Download this model**, or point **Extra folder** at files you already have. It wants about 32 GB of
memory between RAM and graphics card; on an NVIDIA card the app keeps the model's "experts" in RAM and caches the busy ones on the
card. It runs on a newer llama.cpp build (b13171), fetched the same way.

**What has been tested:** on a PC with only integrated graphics, the CPU path and the fallbacks (no device, failed load, crash while
answering, the last three simulated). Swift Qwen4 also loaded and answered two short questions correctly on the CPU of a 16 GB PC
(i7-10700T): it wrote about 2.3 to 2.9 tokens/s and read about 3 to 4 tokens/s on those tiny prompts, which is far too slow for real
page-reading steps, so keep the default model on such a machine. **Not tested:** any real CUDA or Vulkan card, and Qwen4 on a full
web page.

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

The release workflow builds the installer on GitHub (tags `v0.1.0` to `v0.4.0` so far), and the installer it built for `v0.1.2` has
been installed and run. Searching hard, ad-heavy ROM sites is still a work in progress: the tool now finds the right item page on
sites such as vimm.net, but the final download button there is for you to press.

Not done or not verified: the installer is unsigned; ClamAV detection of a real infection was not
exercised (Windows Defender removes the test file first; the fail-closed path is proven); the ClamAV archive's Cisco signature is not
checked; sites that need clicks, countdowns or bot checks are out of reach by design; there is no login or multi-user support.

## Future ideas (to do)

- **Signed-in browsing.** Some pages and files are only reachable when you are logged in (for example Google Drive or Docs). The idea:
  you log in once, by hand, in a browser window the app opens, and the app keeps that browser profile in its own data folder so the
  headless browser can work as you on the sites you allow. Open questions before building it: which profile or site list may use the
  saved session (it must never apply to *Any site* web search), how it is stored and protected on disk (cookies are as sensitive as a
  password), how to show and revoke it, what to do when a login expires or asks for a second step, and Google blocking sign-in from
  automated browsers (a one-time manual login in a normal window is the likely path). Never type or store your password in the app.
- **Test the GPU paths on real hardware** (see *GPU and larger models* above): neither CUDA nor a Vulkan card has been tried yet.
- **Pixel-level clicking** for pages with no usable link (a download that is a button, a form, a canvas): see the notes under
  *Eyes for the browser* below.

### Eyes for the browser (notes from a spike, December 2026)

Today the model picks links from the page's own link list. A pixel-level helper would cover pages with no usable link. Two small
vision models were looked at; neither is built into the app.

- **Holo-3.1-0.8B** (H Company, Apache-2.0, a Qwen 3.5 0.8B fine-tune). Runs in the bundled llama.cpp as a 0.8 GB file plus a 0.2 GB
  vision file. Tried on four real pages (GitHub release link, Wikipedia search button, a Debian file list, Alpine downloads) at
  1280x800 on this CPU: about **9 to 11 seconds per click** (about 1,050 prompt tokens at about 120 tokens/s, then about 20 tokens at
  21/s). With the prompt `Localize an element on the GUI image according to the provided target and output a click position. You
  must output a valid JSON following the format: {"action": "click_absolute", "x": <int>, "y": <int>}` it answered on a **0 to 1000
  grid** (multiply by width/1000 and height/1000) and landed on the target **3 of 4 times**; it missed a 22x17 px link in a long file
  list and once returned a list instead of a number. Two other prompt styles did worse (0 of 4 and 2 of 4). Four trials is a tiny sample.
  The motivating case, vimm.net's download button, could not be tested: the site showed a Cloudflare human check, which this tool does
  not attempt to pass.
- **Dexter-1 0.8B** (Steelman Labs, Apache-2.0, a fine-tune of Holo-3.1-0.8B) drives the mouse live, about every 133 ms, from two
  recent frames, a crop around the cursor and the last 2 seconds of mouse positions. Its server needs Python 3.13 with a pinned
  torch/transformers/lerobot stack and a CUDA GPU (or Apple silicon, slower and lower quality); its only client captures a Mac screen.
  The wire protocol is small (msgpack over a websocket: JPEG frames and a 5-number mouse state in, mouse-state rows out), so a client
  driving a Playwright page is possible, but this PC has no suitable GPU, so it would need a rented GPU or Steelman's hosted API,
  and page screenshots would leave the PC. It is not available as a GGUF. Its published benchmark numbers are the vendor's own.
- **Where it would plug in:** as a swappable "click this" step after the planner (Gemma or OpenRouter) decides what to do, always
  acting through our own browser session so the domain list, watchdog and verification stay in force. A pixel click must never be
  used to get past a bot check or login wall.

## Which version am I running?

The window title bar shows it: `Auto-Downloader v0.4.0`. Compare it with the number on the
[Releases page](https://github.com/DexterLagan/Auto-Downloader/releases/latest). The page also shows a build stamp (date and time of the code).

## Release history

**v0.4.0 (2026-12-13): graphics card detection, optional larger model**
- The app **detects the processor, memory and graphics cards** and runs the local model on a suitable card (CUDA or Vulkan builds of
  llama.cpp, downloaded when first needed and checksum-checked), falling back to the CPU if that fails. **Settings** shows what it
  found and can force the processor. No real card has been tried yet.
- **Choice of local model**: Gemma 4 E4B stays the default; **Swift Qwen4 35B-A3B** (35.2 GB) is an optional download for machines
  with about 32 GB of memory or more. You can also point the app at a folder that already holds the files.
- The local model server now takes a free port instead of a fixed one.

**v0.3.0 (2026-12-11): save web pages, new screenshot**
- New: **save a web page as PDF and/or one self-contained HTML file**, as a job type. Add jobs has a *What to do* selector (CSV: a `save`
  column) and the research list has the same selector. The HTML has its stylesheets, images and fonts inlined, no scripts, frames or
  plug-ins, and a policy that blocks scripts; it opens offline with no web requests. Files are checked (type, size, file header,
  SHA-256 recorded, ClamAV, no script) and filed in the library, or in review on any failure. Bot-check pages are never bypassed.
- The README has a new screenshot of the chat-and-browser layout, a *Future ideas* section (signed-in browsing) and the notes from a
  small-vision-model spike (Holo-3.1-0.8B, Dexter-1).

**v0.2.1 (2026-12-10): chat and preview fixes**
- **Clear chat** button (keeps the list); **New project** still clears both.
- The live preview is a plain black box until the first screenshot, instead of a broken-image icon.
- The assistant looks for the page of the exact item you asked for. If it cannot find it, it adds the exact title *without* an
  address (the job then searches by name) instead of adding a general site. It recognises bot-check pages ("Just a moment"), goes back
  to the earlier results, and cannot add a search-engine results page to the list.

**v0.2.0 (2026-12-10): research assistant, OpenRouter, new layout**
- New: **research assistant chat**. Describe a project; the model searches the web, opens pages and builds a list of names, addresses
  and reasons. You edit the list, tick entries and **Queue the ticked entries**. It cannot download anything. The conversation and list
  survive restarts. It asks a question instead of searching when the request names no subject.
- New: **OpenRouter** as an optional model provider with a model selector (type to search; shows context size and price) and a
  **Save key** box. The key lives only in the app's data folder, never on the page or in the repository. The assistant's web search
  uses OpenRouter's web search when it is selected. Selecting OpenRouter without a key falls back to the local model.
- New layout: the assistant is a left column (about a third of the window, resizable, remembered); the live browser is on the right,
  always visible, with the controls below it.
- A visible **Settings saved** confirmation and toasts for every notice.
- The **local model is the default** again. The local client now also reports llama.cpp's tokens-per-second.
- Measured, not shipped: Gemma 4 12B Q4_K_M was three times slower than the default E4B model with no better picks on an 11-prompt
  test, so E4B stays.

**v0.1.3 (2026-12-08): item pages and queue clean-up**
- The search stops at an item page whose download is a button or form and sends the job to review with that page's address.
- A site's name-words are not searched twice on the same site once they gave real results.
- Buttons: **Clear queue**, **Discard all** (review queue) and **Clear discarded** (job list).

**v0.1.2 (2026-12-07): better site searches**
- For a site's own search, the platform-free words go first (`Sims 2` finds every console where `Sims 2 Xbox` finds nothing); the
  model picks the console from the result's table row, which it is now shown. A clearer log when it gives up.

**v0.1.1 (2026-12-06): patience, and the version in the title**
- The window title shows the version; the project is under the Apache 2.0 license.
- A title is no longer one attempt: a ladder of search words, a relevance check that ignores filler and platform words and re-checks
  late-loading results, retries, up to 30 minutes per title, 60-second pauses, and one download at a time. One site is searched
  fully before the next.

**v0.1.0 (2026-12-05): first build**
- Source profiles (domain allowlists), jobs by title, verification and review queue, ClamAV, the live browser panel, profile editing,
  taught-site recipes, the watchdog, and the per-user Windows installer built by GitHub Actions. (The v0.1.0 release was withdrawn
  and replaced by v0.1.1; its tag remains.)

## License

Apache License 2.0, see [LICENSE](LICENSE). The program downloads other software on first run, each under its own terms: llama.cpp
(MIT), the Gemma 4 model (Google's Gemma terms), ClamAV (GPL v2) and Chromium via Playwright. None of them is bundled in the installer.
