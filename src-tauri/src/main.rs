//! Auto-Downloader desktop shell.
//!
//! Starts the Python engine (`python -m app.web`) on a random localhost port with a per-launch secret,
//! waits until it answers, then points the window at it. Everything the engine starts (llama-server,
//! Chromium, ClamAV) lives in a Windows job object, so it all dies with this process, even on a crash.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::fs::{self, File};
use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::os::windows::io::AsRawHandle;
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use tauri::{AppHandle, Manager, RunEvent};

mod setup;

static BOOTING: AtomicBool = AtomicBool::new(false);

const CREATE_NO_WINDOW: u32 = 0x0800_0000;
const START_TIMEOUT: Duration = Duration::from_secs(60);

struct Backend {
    child: Mutex<Option<Child>>,
    #[allow(dead_code)]
    job: usize, // job object handle; kept open for the life of the process
}

/// Where runtime\, models\ and data\ live. Dev: set AUTODL_HOME to the repo. Installed: %LOCALAPPDATA%.
fn app_home() -> PathBuf {
    if let Some(h) = std::env::var_os("AUTODL_HOME") {
        return PathBuf::from(h);
    }
    let base = std::env::var_os("LOCALAPPDATA").map(PathBuf::from).unwrap_or_else(std::env::temp_dir);
    base.join("Auto-Downloader")
}

/// Default downloads folder: D:\Auto-Downloads if there is a D: drive, else Downloads\Auto-Downloads.
fn downloads_root() -> PathBuf {
    if let Some(r) = std::env::var_os("AUTODL_ROOT") {
        return PathBuf::from(r);
    }
    if Path::new("D:\\").exists() {
        return PathBuf::from("D:\\Auto-Downloads");
    }
    let profile = std::env::var_os("USERPROFILE").map(PathBuf::from).unwrap_or_else(std::env::temp_dir);
    profile.join("Downloads").join("Auto-Downloads")
}

/// Returns (python.exe, working dir that contains the `app` package).
fn find_engine(handle: &AppHandle, home: &Path) -> Result<(PathBuf, PathBuf), String> {
    if let Ok(res) = handle.path().resource_dir() {
        let py = res.join("python").join("python.exe");
        if py.exists() && res.join("app").exists() {
            return Ok((py, res));
        }
    }
    let py = home.join("runtime").join("python").join("python.exe");
    if py.exists() && home.join("app").exists() {
        return Ok((py, home.to_path_buf()));
    }
    Err(format!("Python runtime not found (looked in the install folder and {}).", home.display()))
}

fn random_token() -> String {
    let mut b = [0u8; 24];
    getrandom::fill(&mut b).expect("system random source");
    b.iter().map(|x| format!("{x:02x}")).collect()
}

fn free_port() -> Result<u16, String> {
    let l = TcpListener::bind("127.0.0.1:0").map_err(|e| e.to_string())?;
    l.local_addr().map(|a| a.port()).map_err(|e| e.to_string())
}

fn healthy(port: u16) -> bool {
    let addr = format!("127.0.0.1:{port}").parse().unwrap();
    let Ok(mut s) = TcpStream::connect_timeout(&addr, Duration::from_millis(500)) else { return false };
    let _ = s.set_read_timeout(Some(Duration::from_secs(2)));
    if s.write_all(b"GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n").is_err() {
        return false;
    }
    let mut buf = String::new();
    let _ = s.read_to_string(&mut buf);
    buf.starts_with("HTTP/1.1 200")
}

fn make_job() -> usize {
    use windows_sys::Win32::System::JobObjects::*;
    unsafe {
        let job = CreateJobObjectW(std::ptr::null(), std::ptr::null());
        if job.is_null() {
            return 0;
        }
        let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        SetInformationJobObject(
            job,
            JobObjectExtendedLimitInformation,
            &info as *const _ as *const _,
            std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
        );
        job as usize
    }
}

fn add_to_job(job: usize, child: &Child) {
    use windows_sys::Win32::System::JobObjects::AssignProcessToJobObject;
    if job != 0 {
        unsafe {
            AssignProcessToJobObject(job as _, child.as_raw_handle() as _);
        }
    }
}

fn start_backend(handle: &AppHandle, home: &Path, py: &Path, cwd: &Path) -> Result<String, String> {
    let home = home.to_path_buf();
    let port = free_port()?;
    let token = random_token();

    fs::create_dir_all(home.join("data")).map_err(|e| e.to_string())?;
    let log = File::create(home.join("data").join("backend.log")).map_err(|e| e.to_string())?;
    let log2 = log.try_clone().map_err(|e| e.to_string())?;

    if let Some(mut old) = handle.state::<Backend>().child.lock().unwrap().take() {
        let _ = old.kill(); // a retry after a failed start
    }
    let child = Command::new(py)
        .args(["-m", "app.web"])
        .current_dir(cwd)
        .env("AUTODL_HOME", &home)
        .env("AUTODL_ROOT", downloads_root())
        .env("AUTODL_PORT", port.to_string())
        .env("AUTODL_TOKEN", &token)
        .env("PYTHONUNBUFFERED", "1")
        .stdin(Stdio::null())
        .stdout(Stdio::from(log))
        .stderr(Stdio::from(log2))
        .creation_flags(CREATE_NO_WINDOW)
        .spawn()
        .map_err(|e| format!("could not start {}: {e}", py.display()))?;

    let state = handle.state::<Backend>();
    add_to_job(state.job, &child);
    *state.child.lock().unwrap() = Some(child);

    let t0 = Instant::now();
    while t0.elapsed() < START_TIMEOUT {
        if healthy(port) {
            return Ok(format!("http://127.0.0.1:{port}/?token={token}"));
        }
        if let Some(c) = state.child.lock().unwrap().as_mut() {
            if let Ok(Some(status)) = c.try_wait() {
                return Err(format!("the engine exited early ({status}). See {}", home.join("data").join("backend.log").display()));
            }
        }
        std::thread::sleep(Duration::from_millis(250));
    }
    Err(format!("the engine did not answer within {} s. See {}", START_TIMEOUT.as_secs(), home.join("data").join("backend.log").display()))
}

/// Show progress on the splash page.
fn splash(handle: &AppHandle, js: &str) {
    if let Some(win) = handle.get_webview_window("main") {
        let _ = win.eval(js);
    }
}

/// Setup (downloads), then start the engine, then show it. Runs on its own thread.
fn boot(handle: AppHandle) {
    let home = app_home();
    splash(&handle, "window.reset && window.reset()");
    let result = (|| {
        let (py, cwd) = find_engine(&handle, &home)?;
        let report = |label: &str, step: usize, steps: usize, done: u64, total: u64| {
            let msg = serde_json::json!({"label": label, "step": step, "steps": steps, "done": done, "total": total});
            splash(&handle, &format!("window.setup({msg})"));
        };
        setup::ensure_all(&setup::Ctx { home: &home, python: &py, cwd: &cwd, report: &report })?;
        splash(&handle, "window.starting && window.starting()");
        start_backend(&handle, &home, &py, &cwd)
    })();
    match result {
        Ok(url) => {
            if let Some(win) = handle.get_webview_window("main") {
                let _ = win.navigate(url.parse().expect("valid url"));
            }
        }
        Err(msg) => splash(&handle, &format!("window.showError({})", serde_json::to_string(&msg).unwrap())),
    }
    BOOTING.store(false, Ordering::SeqCst);
}

#[tauri::command]
fn retry(handle: AppHandle) {
    if !BOOTING.swap(true, Ordering::SeqCst) {
        std::thread::spawn(move || boot(handle));
    }
}

fn main() {
    let app = tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![retry])
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            if let Some(w) = app.get_webview_window("main") {
                let _ = w.unminimize();
                let _ = w.set_focus();
            }
        }))
        .setup(|app| {
            app.manage(Backend { child: Mutex::new(None), job: make_job() });
            BOOTING.store(true, Ordering::SeqCst);
            let handle = app.handle().clone();
            std::thread::spawn(move || boot(handle));
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building the app");

    app.run(|handle, event| {
        if let RunEvent::Exit = event {
            if let Some(b) = handle.try_state::<Backend>() {
                if let Some(mut c) = b.child.lock().unwrap().take() {
                    let _ = c.kill();
                }
            }
        }
    });
}
