//! First-run setup: fetch everything the engine needs that is too big or too fresh to ship in the installer.
//!
//! Each component has a cheap "is it there?" check, so a normal launch costs nothing. Downloads resume from a
//! `.part` file, are checked against a pinned or API-published sha256, and are unpacked into a temporary folder
//! that is renamed into place only when complete.

use std::fs::{self, File, OpenOptions};
use std::io::{Read, Write};
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant, SystemTime};

use sha2::{Digest, Sha256};

const CREATE_NO_WINDOW: u32 = 0x0800_0000;

// llama.cpp is pinned: this is the build the benchmarks and the 34-title test were run with.
const LLAMA_URL: &str = "https://github.com/ggml-org/llama.cpp/releases/download/b12859/llama-b12859-bin-win-cpu-x64.zip";
const LLAMA_SHA256: &str = "d62318c961794b46b690470490a856397d242f65d1a9122ace0a1dcbc82b8cc4";
const LLAMA_SIZE: u64 = 25_420_861;

// Default model (Gemma 4 E4B, Q4_K_M). Hash from the Hugging Face LFS listing.
pub const MODEL_FILE: &str = "gemma-4-E4B-it-Q4_K_M.gguf";
const MODEL_URL: &str = "https://huggingface.co/unsloth/gemma-4-E4B-it-GGUF/resolve/main/gemma-4-E4B-it-Q4_K_M.gguf";
const MODEL_SHA256: &str = "85a896a047553e842f25297ee5b031d64ff30147d9c4af17b1e4b394cd1fab87";
const MODEL_SIZE: u64 = 4_977_171_584;

// ClamAV is not pinned: the latest official Windows x64 zip is looked up when it is first needed.
const CLAMAV_RELEASE_API: &str = "https://api.github.com/repos/Cisco-Talos/clamav/releases/latest";
const CLAMAV_APPROX_SIZE: u64 = 230_000_000;
const CLAMAV_DB_MAX_AGE: Duration = Duration::from_secs(24 * 3600);

/// Progress sink: (step label, step number, step count, bytes done, bytes total (0 = unknown)).
pub type Report<'a> = &'a dyn Fn(&str, usize, usize, u64, u64);

pub struct Ctx<'a> {
    pub home: &'a Path,
    pub python: &'a Path,
    pub cwd: &'a Path,
    pub report: Report<'a>,
}

fn agent() -> ureq::Agent {
    ureq::Agent::config_builder()
        .http_status_as_error(false)
        .timeout_connect(Some(Duration::from_secs(20)))
        .timeout_recv_response(Some(Duration::from_secs(60)))
        .build()
        .into()
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

fn sha256_file(path: &Path, mut tick: impl FnMut(u64)) -> Result<String, String> {
    let mut f = File::open(path).map_err(|e| e.to_string())?;
    let mut h = Sha256::new();
    let mut buf = vec![0u8; 1 << 20];
    let mut done = 0u64;
    loop {
        let n = f.read(&mut buf).map_err(|e| e.to_string())?;
        if n == 0 {
            break;
        }
        h.update(&buf[..n]);
        done += n as u64;
        tick(done);
    }
    Ok(hex(&h.finalize()))
}

/// Download `url` to `dest`, resuming a previous `.part` file, and check the sha256.
fn download(url: &str, dest: &Path, sha256: &str, label: &str, step: (usize, usize), ctx: &Ctx) -> Result<(), String> {
    if let Some(p) = dest.parent() {
        fs::create_dir_all(p).map_err(|e| e.to_string())?;
    }
    let part = PathBuf::from(format!("{}.part", dest.display()));
    let ag = agent();

    for attempt in 0..4 {
        let have = fs::metadata(&part).map(|m| m.len()).unwrap_or(0);
        let mut req = ag.get(url);
        if have > 0 {
            req = req.header("Range", format!("bytes={have}-"));
        }
        let res = req.call().map_err(|e| format!("{label}: {e}"));
        let mut res = match res {
            Ok(r) => r,
            Err(e) if attempt < 3 => {
                std::thread::sleep(Duration::from_secs(2 << attempt));
                let _ = e;
                continue;
            }
            Err(e) => return Err(e),
        };
        let status = res.status().as_u16();
        let (mut file, mut done, total) = match status {
            206 => {
                let rest = res.body().content_length().unwrap_or(0);
                (OpenOptions::new().append(true).open(&part).map_err(|e| e.to_string())?, have, have + rest)
            }
            200 => {
                let total = res.body().content_length().unwrap_or(0);
                (File::create(&part).map_err(|e| e.to_string())?, 0, total)
            }
            416 => break, // the .part file is already the whole file
            s => {
                if attempt < 3 {
                    std::thread::sleep(Duration::from_secs(2 << attempt));
                    continue;
                }
                return Err(format!("{label}: server answered HTTP {s}"));
            }
        };
        let mut body = res.body_mut().as_reader();
        let mut buf = vec![0u8; 256 * 1024];
        let mut last = Instant::now();
        let mut broken = false;
        loop {
            match body.read(&mut buf) {
                Ok(0) => break,
                Ok(n) => {
                    file.write_all(&buf[..n]).map_err(|e| format!("{label}: cannot write: {e}"))?;
                    done += n as u64;
                    if last.elapsed() > Duration::from_millis(150) {
                        (ctx.report)(&format!("Downloading {label}"), step.0, step.1, done, total);
                        last = Instant::now();
                    }
                }
                Err(_) => {
                    broken = true; // dropped connection: retry and resume
                    break;
                }
            }
        }
        drop(file);
        let size = fs::metadata(&part).map(|m| m.len()).unwrap_or(0);
        if broken || (total > 0 && size < total) {
            if attempt < 3 {
                std::thread::sleep(Duration::from_secs(2 << attempt));
                continue;
            }
            return Err(format!("{label}: the connection kept dropping ({size} of {total} bytes). Run again to resume."));
        }
        break;
    }

    (ctx.report)(&format!("Checking {label}"), step.0, step.1, 0, 0);
    let size = fs::metadata(&part).map(|m| m.len()).unwrap_or(0);
    let got = sha256_file(&part, |d| {
        (ctx.report)(&format!("Checking {label}"), step.0, step.1, d, size);
    })?;
    if !got.eq_ignore_ascii_case(sha256) {
        let _ = fs::remove_file(&part); // corrupt or tampered: do not resume from it
        return Err(format!("{label}: checksum mismatch (got {got}). The file was deleted; try again."));
    }
    fs::rename(&part, dest).map_err(|e| format!("{label}: {e}"))?;
    Ok(())
}

/// Unpack a zip into `final_dir` (via a temporary folder), dropping a single common top-level folder.
fn unzip_into(zip_path: &Path, final_dir: &Path, label: &str, step: (usize, usize), ctx: &Ctx) -> Result<(), String> {
    let tmp = PathBuf::from(format!("{}.new", final_dir.display()));
    let _ = fs::remove_dir_all(&tmp);
    fs::create_dir_all(&tmp).map_err(|e| e.to_string())?;
    let mut zip = zip::ZipArchive::new(File::open(zip_path).map_err(|e| e.to_string())?).map_err(|e| format!("{label}: {e}"))?;

    // Is everything under one top-level folder?
    let mut top: Option<String> = None;
    let mut single = true;
    for i in 0..zip.len() {
        let name = zip.by_index(i).map_err(|e| e.to_string())?.name().replace('\\', "/");
        let first = name.split('/').next().unwrap_or("").to_string();
        if !name.contains('/') {
            single = false;
            break;
        }
        match &top {
            None => top = Some(first),
            Some(t) if *t != first => {
                single = false;
                break;
            }
            _ => {}
        }
    }
    let strip = if single { top } else { None };

    let n = zip.len();
    let mut last = Instant::now();
    for i in 0..n {
        let mut entry = zip.by_index(i).map_err(|e| e.to_string())?;
        let Some(rel) = entry.enclosed_name() else { continue }; // refuses ../ and absolute paths
        let rel = match &strip {
            Some(t) => match rel.strip_prefix(t) {
                Ok(r) => r.to_path_buf(),
                Err(_) => rel,
            },
            None => rel,
        };
        if rel.as_os_str().is_empty() {
            continue;
        }
        let out = tmp.join(rel);
        if entry.is_dir() {
            fs::create_dir_all(&out).map_err(|e| e.to_string())?;
        } else {
            if let Some(p) = out.parent() {
                fs::create_dir_all(p).map_err(|e| e.to_string())?;
            }
            let mut f = File::create(&out).map_err(|e| format!("{label}: {e}"))?;
            std::io::copy(&mut entry, &mut f).map_err(|e| format!("{label}: {e}"))?;
        }
        if last.elapsed() > Duration::from_millis(150) {
            (ctx.report)(&format!("Unpacking {label}"), step.0, step.1, i as u64, n as u64);
            last = Instant::now();
        }
    }
    if final_dir.exists() {
        // keep anything the user or freshclam already put there (virus database, config)
        for keep in ["db", "freshclam.conf"] {
            let (from, to) = (final_dir.join(keep), tmp.join(keep));
            if from.exists() && !to.exists() {
                let _ = fs::rename(&from, &to);
            }
        }
        fs::remove_dir_all(final_dir).map_err(|e| format!("{label}: cannot replace old files: {e}"))?;
    }
    fs::rename(&tmp, final_dir).map_err(|e| format!("{label}: {e}"))
}

fn free_bytes(path: &Path) -> Option<u64> {
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::Storage::FileSystem::GetDiskFreeSpaceExW;
    let mut p = path;
    while !p.exists() {
        p = p.parent()?;
    }
    let wide: Vec<u16> = p.as_os_str().encode_wide().chain(Some(0)).collect();
    let mut free = 0u64;
    let ok = unsafe { GetDiskFreeSpaceExW(wide.as_ptr(), &mut free, std::ptr::null_mut(), std::ptr::null_mut()) };
    (ok != 0).then_some(free)
}

// --- the components -----------------------------------------------------------------------------

fn llama_present(home: &Path) -> bool {
    home.join("runtime/llama.cpp/llama-server.exe").exists()
}
fn model_present(home: &Path) -> bool {
    fs::metadata(home.join("models").join(MODEL_FILE)).map(|m| m.len() == MODEL_SIZE).unwrap_or(false)
}
fn clamav_present(home: &Path) -> bool {
    home.join("runtime/clamav/clamscan.exe").exists() && home.join("runtime/clamav/freshclam.exe").exists()
}
fn chromium_present(home: &Path) -> bool {
    fs::read_dir(home.join("runtime/browsers"))
        .map(|d| d.flatten().any(|e| e.file_name().to_string_lossy().starts_with("chromium-")))
        .unwrap_or(false)
}
/// Newest signature file age; None if there is no database at all.
fn clam_db_age(home: &Path) -> Option<Duration> {
    let db = home.join("runtime/clamav/db");
    let newest = ["daily.cvd", "daily.cld", "main.cvd", "main.cld"]
        .iter()
        .filter_map(|n| fs::metadata(db.join(n)).ok()?.modified().ok())
        .max()?;
    Some(SystemTime::now().duration_since(newest).unwrap_or_default())
}
fn clam_db_exists(home: &Path) -> bool {
    clam_db_age(home).is_some() && ["main.cvd", "main.cld"].iter().any(|n| home.join("runtime/clamav/db").join(n).exists())
}

fn install_llama(ctx: &Ctx, step: (usize, usize)) -> Result<(), String> {
    let zip = ctx.home.join("runtime/downloads/llama.cpp.zip");
    download(LLAMA_URL, &zip, LLAMA_SHA256, "llama.cpp", step, ctx)?;
    unzip_into(&zip, &ctx.home.join("runtime/llama.cpp"), "llama.cpp", step, ctx)?;
    let _ = fs::remove_file(zip);
    Ok(())
}

fn install_model(ctx: &Ctx, step: (usize, usize)) -> Result<(), String> {
    download(MODEL_URL, &ctx.home.join("models").join(MODEL_FILE), MODEL_SHA256, "language model (about 5 GB)", step, ctx)
}

fn install_clamav(ctx: &Ctx, step: (usize, usize)) -> Result<(), String> {
    (ctx.report)("Looking up the latest ClamAV", step.0, step.1, 0, 0);
    let mut res = agent().get(CLAMAV_RELEASE_API).header("Accept", "application/vnd.github+json").call().map_err(|e| format!("ClamAV lookup: {e}"))?;
    if res.status().as_u16() != 200 {
        return Err(format!("ClamAV lookup: GitHub answered HTTP {}", res.status().as_u16()));
    }
    let text = res.body_mut().read_to_string().map_err(|e| format!("ClamAV lookup: {e}"))?;
    let v: serde_json::Value = serde_json::from_str(&text).map_err(|e| e.to_string())?;
    let asset = v["assets"]
        .as_array()
        .and_then(|a| a.iter().find(|x| x["name"].as_str().map(|n| n.ends_with(".win.x64.zip")).unwrap_or(false)))
        .ok_or("ClamAV lookup: no Windows x64 zip in the latest release")?;
    let url = asset["browser_download_url"].as_str().ok_or("ClamAV lookup: no download URL")?;
    if !url.starts_with("https://github.com/Cisco-Talos/clamav/releases/download/") {
        return Err(format!("ClamAV lookup: unexpected download host: {url}"));
    }
    let sha = asset["digest"].as_str().and_then(|d| d.strip_prefix("sha256:")).ok_or("ClamAV lookup: release lists no sha256")?;
    let zip = ctx.home.join("runtime/downloads/clamav.zip");
    download(url, &zip, sha, "ClamAV", step, ctx)?;
    unzip_into(&zip, &ctx.home.join("runtime/clamav"), "ClamAV", step, ctx)?;
    let _ = fs::remove_file(zip);
    Ok(())
}

fn update_clam_db(ctx: &Ctx, step: (usize, usize), must_succeed: bool) -> Result<(), String> {
    let dir = ctx.home.join("runtime/clamav");
    let db = dir.join("db");
    fs::create_dir_all(&db).map_err(|e| e.to_string())?;
    let conf = dir.join("freshclam.conf");
    fs::write(&conf, format!("DatabaseDirectory {}\nDatabaseMirror database.clamav.net\n", db.display())).map_err(|e| e.to_string())?;
    (ctx.report)("Updating virus signatures", step.0, step.1, 0, 0);
    let out = Command::new(dir.join("freshclam.exe"))
        .arg(format!("--config-file={}", conf.display()))
        .arg(format!("--datadir={}", db.display()))
        .current_dir(&dir)
        .stdin(Stdio::null())
        .creation_flags(CREATE_NO_WINDOW)
        .output()
        .map_err(|e| format!("freshclam: {e}"))?;
    if !out.status.success() && (must_succeed || !clam_db_exists(ctx.home)) {
        let msg = String::from_utf8_lossy(&out.stdout);
        let tail: Vec<&str> = msg.lines().rev().take(3).collect();
        return Err(format!("Virus signature download failed: {}", tail.into_iter().rev().collect::<Vec<_>>().join(" / ")));
    }
    Ok(())
}

fn install_chromium(ctx: &Ctx, step: (usize, usize)) -> Result<(), String> {
    (ctx.report)("Downloading the browser (Chromium)", step.0, step.1, 0, 0);
    let out = Command::new(ctx.python)
        .args(["-m", "playwright", "install", "chromium"])
        .current_dir(ctx.cwd)
        .env("PLAYWRIGHT_BROWSERS_PATH", ctx.home.join("runtime/browsers"))
        .stdin(Stdio::null())
        .creation_flags(CREATE_NO_WINDOW)
        .output()
        .map_err(|e| format!("playwright: {e}"))?;
    if !out.status.success() || !chromium_present(ctx.home) {
        let msg = String::from_utf8_lossy(&out.stderr);
        return Err(format!("Chromium download failed: {}", msg.lines().rev().find(|l| !l.trim().is_empty()).unwrap_or("unknown error")));
    }
    Ok(())
}

#[derive(Clone, Copy, PartialEq)]
enum Task {
    Llama,
    Model,
    Clamav,
    ClamDb,
    Chromium,
}

/// Fetch whatever is missing (or stale). A normal launch finds everything and returns at once.
pub fn ensure_all(ctx: &Ctx) -> Result<(), String> {
    let h = ctx.home;
    let mut todo = Vec::new();
    if !llama_present(h) {
        todo.push(Task::Llama);
    }
    if !chromium_present(h) {
        todo.push(Task::Chromium);
    }
    let fresh_clam = !clamav_present(h);
    if fresh_clam {
        todo.push(Task::Clamav);
    }
    if fresh_clam || !clam_db_exists(h) || clam_db_age(h).map(|a| a > CLAMAV_DB_MAX_AGE).unwrap_or(true) {
        todo.push(Task::ClamDb);
    }
    if !model_present(h) {
        todo.push(Task::Model);
    }
    if todo.is_empty() {
        return Ok(());
    }

    let mut need = 0u64;
    for t in &todo {
        need += match t {
            Task::Llama => LLAMA_SIZE * 3,
            Task::Model => MODEL_SIZE + (MODEL_SIZE / 50),
            Task::Clamav => CLAMAV_APPROX_SIZE * 4,
            Task::ClamDb => 400_000_000,
            Task::Chromium => 600_000_000,
        };
    }
    fs::create_dir_all(h).map_err(|e| format!("cannot create {}: {e}", h.display()))?;
    if let Some(free) = free_bytes(h) {
        if free < need {
            return Err(format!(
                "Not enough free disk space on the drive holding {}: need about {:.1} GB, have {:.1} GB.",
                h.display(),
                need as f64 / 1e9,
                free as f64 / 1e9
            ));
        }
    }

    let n = todo.len();
    for (i, t) in todo.iter().enumerate() {
        let step = (i + 1, n);
        match t {
            Task::Llama => install_llama(ctx, step)?,
            Task::Chromium => install_chromium(ctx, step)?,
            Task::Clamav => install_clamav(ctx, step)?,
            Task::ClamDb => update_clam_db(ctx, step, fresh_clam)?,
            Task::Model => install_model(ctx, step)?,
        }
    }
    Ok(())
}
