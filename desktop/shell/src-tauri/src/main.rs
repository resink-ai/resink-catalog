// Resink Catalog desktop app: one window, one engine process.
//
// At launch the app starts the packaged engine first (`serve --port 0 --no-browser --exit-with-parent`), then opens
// a plain start window, so the webview's set-up and the engine's start overlap. When the engine prints its address
// and answers /healthz, a UI window on the engine's page replaces the start window. If the engine cannot start, or
// stops while the app is open, the window shows the start page again, with a plain message, a "Restart engine"
// button and the engine's own output behind "Details". Quitting stops the engine. A second launch focuses the window.
//
// Security: the engine listens on 127.0.0.1 only and needs its token (unchanged product behaviour). The app reads
// the token from the engine's first stdout line and never writes it anywhere: the first line is not logged. It does
// NOT pass the token in the URL fragment as a browser link does: WebKitGTK's disk cache stores a page's original URL,
// fragment included, so the token would land on disk. Instead the UI window gets an initialization script (held in
// memory only) that puts the token in sessionStorage for exactly http://127.0.0.1:<port>, where the web UI already
// looks for it (web/src/token.ts), and the window opens http://127.0.0.1:<port>/ with no token in it.
// The start page's two commands (engine_status, restart_engine) are allowed for the app's own pages only, never for
// the engine's page (capabilities/default.json, build.rs).
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::fs::{File, OpenOptions};
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU16, AtomicU64, Ordering};
use std::sync::mpsc;
use std::sync::{Arc, Condvar, Mutex, OnceLock};
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use serde::Serialize;
use tauri::path::BaseDirectory;
use tauri::webview::PageLoadEvent;
use tauri::{AppHandle, Manager, RunEvent, Url, WebviewUrl, WebviewWindowBuilder};

const START_TIMEOUT: Duration = Duration::from_secs(90); // first start on a cold disk, antivirus scanning, ...
const STOP_GRACE: Duration = Duration::from_secs(6);
const TAIL_LINES: usize = 40; // the engine's last stderr lines, shown behind "Details"

static T0: OnceLock<Instant> = OnceLock::new();
static LOG: OnceLock<Mutex<File>> = OnceLock::new();
static ENGINE_LOG: OnceLock<Mutex<File>> = OnceLock::new();
static LOG_DIR: OnceLock<PathBuf> = OnceLock::new();

fn ms() -> u128 {
    T0.get().map(|t| t.elapsed().as_millis()).unwrap_or(0)
}

/// What a log line may say about a place: every absolute path (`/a/b/c`, `C:\\a\\b`, `C:/a/b`, `\\\\server\\x`)
/// becomes `…/c`. The log keeps the name, never where a person keeps their files or what their user name is.
fn redact(s: &str) -> String {
    let b: Vec<char> = s.chars().collect();
    let edge = |i: usize| i == 0 || matches!(b[i - 1], ' ' | '\'' | '"' | '(' | '=' | '[' | ',' | '\t');
    let end = |c: char| matches!(c, ' ' | '\'' | '"' | ')' | ',' | '\t' | ']');
    let mut out = String::with_capacity(s.len());
    let mut i = 0;
    while i < b.len() {
        let posix = b[i] == '/' && b.get(i + 1).is_some_and(|c| !matches!(c, '/' | ' ') && !end(*c));
        let drive = b[i].is_ascii_alphabetic() && b.get(i + 1) == Some(&':') && matches!(b.get(i + 2), Some('\\') | Some('/'));
        let unc = b[i] == '\\' && b.get(i + 1) == Some(&'\\');
        if edge(i) && (posix || drive || unc) {
            // In quotes a path may hold spaces: it runs to the closing quote.
            let quote = if i > 0 && matches!(b[i - 1], '\'' | '"') { Some(b[i - 1]) } else { None };
            let mut j = i;
            while j < b.len() && (if let Some(q) = quote { b[j] != q } else { !end(b[j]) }) {
                j += 1;
            }
            let path: String = b[i..j].iter().collect();
            out.push_str("…/");
            out.push_str(path.rsplit(['/', '\\']).next().unwrap_or(""));
            i = j;
            continue;
        }
        out.push(b[i]);
        i += 1;
    }
    out
}

/// desktop.log: timings and lifecycle, never a URL, the token or a full path.
fn log(msg: &str) {
    log_whole(&redact(msg));
}

/// A line as it is: only for what has no path of a person's in it (the test probe's injected answers).
fn log_whole(msg: &str) {
    let now = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_millis()).unwrap_or(0);
    let line = format!("{now} +{}ms {msg}\n", ms());
    if let Some(f) = LOG.get() {
        let _ = f.lock().map(|mut f| f.write_all(line.as_bytes()));
    }
    eprint!("{line}");
}

/// engine.log: what the engine prints, with its paths shortened as in desktop.log.
fn engine_log(line: &str) {
    if let Some(f) = ENGINE_LOG.get() {
        let _ = f.lock().map(|mut f| writeln!(f, "{}", redact(line)));
    }
}

/// What the start page shows. `phase`: "starting", "running" or "failed".
#[derive(Clone, Serialize)]
struct Status {
    phase: &'static str,
    message: String,
    detail: String,
}

#[derive(Default)]
struct Engine {
    child: Option<Child>,
    stdin: Option<ChildStdin>, // held open for the engine's life; closing it tells the engine to stop
}

struct State {
    engine: Mutex<Engine>,
    port: AtomicU16,
    quitting: AtomicBool,
    starting: AtomicBool,
    generation: AtomicU64, // one per engine start: a watcher of an older engine stays quiet
    windows: AtomicU64,    // UI windows get fresh labels: ui-1, ui-2, ...
    current: Mutex<String>, // label of the window the user sees
    start_page: Mutex<Option<Url>>,
    status: Mutex<Status>,
    // set once the start window exists: the engine may be ready before it (it starts first, and the first WebView2
    // start on Windows takes 5-7 s), and the UI window must replace the start window, not open beside it
    start_window_ready: (Mutex<bool>, Condvar),
    upgrade_offered: AtomicBool, // the "newer version installed" question is asked once per run
    installed: OnceLock<Installed>,
}

/// What the app knows at start about where it was installed from: its executable and its app-version.txt. After an
/// upgrade over a running app (dpkg, a new bundle dragged to /Applications, an installer), the files at these paths
/// belong to the new version, while this process keeps running the old one.
struct Installed {
    exe: PathBuf,
    version_file: PathBuf,
}

impl State {
    fn mark_start_window_ready(&self) {
        *self.start_window_ready.0.lock().unwrap() = true;
        self.start_window_ready.1.notify_all();
    }

    fn wait_for_start_window(&self) {
        let (lock, cv) = &self.start_window_ready;
        let ready = lock.lock().unwrap();
        let _ = cv.wait_timeout_while(ready, START_TIMEOUT, |ready| !*ready).unwrap();
    }
}

/// Where the engine's executable is. macOS: a nested bundle,
/// `Resink Catalog.app/Contents/Helpers/resink-catalog-engine.app/Contents/MacOS/`, where Apple expects helper code.
/// Linux and Windows: the `engine` folder of the app's resources.
fn engine_dir(app: &AppHandle) -> Result<PathBuf, String> {
    if cfg!(target_os = "macos") {
        let exe = std::env::current_exe().map_err(|e| e.to_string())?;
        let contents = exe.parent().and_then(Path::parent).ok_or("the app is not in a bundle")?;
        return Ok(contents.join("Helpers/resink-catalog-engine.app/Contents/MacOS"));
    }
    app.path().resolve("engine", BaseDirectory::Resource).map_err(|e| e.to_string())
}

/// The engine is a PyInstaller folder shipped inside the app (`resink-catalog-engine`).
fn engine_command(engine_dir: &Path) -> Result<Command, Failure> {
    let exe = engine_dir.join(if cfg!(windows) { "resink-catalog-engine.exe" } else { "resink-catalog-engine" });
    if !exe.is_file() {
        return Err(Failure::new(
            "Resink Catalog is incomplete: its engine is missing. Install the app again.",
            format!("not found: {}", exe.display()),
        ));
    }
    let mut cmd = Command::new(exe);
    // --exit-with-parent: the engine stops when its stdin closes, which happens however the app ends (quit, crash,
    // killed); the app holds the pipe open for the engine's whole life
    cmd.args(["serve", "--port", "0", "--no-browser", "--exit-with-parent"])
        .env("PYTHONUNBUFFERED", "1")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW: no console window for the engine
    }
    Ok(cmd)
}

/// A plain message for the window, and what is behind "Details".
struct Failure {
    message: String,
    detail: String,
}

impl Failure {
    fn new(message: impl Into<String>, detail: impl Into<String>) -> Self {
        Failure { message: message.into(), detail: detail.into() }
    }
}

/// `resink-catalog <version> listening on http://127.0.0.1:<port>/#token=<token>`
fn parse_listen_line(line: &str) -> Option<(u16, String)> {
    let rest = &line[line.find("http://127.0.0.1:")? + "http://127.0.0.1:".len()..];
    let (port, rest) = rest.split_once('/')?;
    let token = rest.strip_prefix("#token=")?.split_whitespace().next()?;
    Some((port.parse().ok()?, token.to_string()))
}

/// The engine says why it stopped on its last `error: ...` line (the CLI's own messages, e.g. "the catalog is being
/// restored"). That sentence is plain enough to show; a traceback is not, and stays behind "Details".
fn plain_reason(tail: &str) -> Option<String> {
    let line = tail.lines().rev().find(|l| l.starts_with("error: "))?;
    let reason = line.trim_start_matches("error: ").trim().trim_end_matches('.');
    if reason.is_empty() {
        return None;
    }
    let mut c = reason.chars();
    let first = c.next()?.to_uppercase().collect::<String>();
    Some(format!("{first}{}.", c.as_str()))
}

fn healthy(port: u16) -> bool {
    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    let Ok(mut s) = TcpStream::connect_timeout(&addr, Duration::from_millis(500)) else { return false };
    let _ = s.set_read_timeout(Some(Duration::from_secs(2)));
    let req = format!("GET /healthz HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n");
    if s.write_all(req.as_bytes()).is_err() {
        return false;
    }
    let mut buf = [0u8; 16];
    matches!(s.read(&mut buf), Ok(n) if n >= 12 && &buf[..12] == b"HTTP/1.1 200")
}

fn set_status(app: &AppHandle, phase: &'static str, message: &str, detail: &str) {
    *app.state::<State>().status.lock().unwrap() =
        Status { phase, message: message.to_string(), detail: detail.to_string() };
}

fn current_window(app: &AppHandle) -> Option<tauri::WebviewWindow> {
    let label = app.state::<State>().current.lock().unwrap().clone();
    app.get_webview_window(&label)
}

/// The start page with the error; a UI window is sent back to it.
fn show_failure(app: &AppHandle, f: &Failure) {
    log(&format!("error shown: {}", f.message));
    let mut detail = f.detail.clone();
    if let Some(dir) = LOG_DIR.get() {
        detail.push_str(&format!("\n\nLogs: {}", dir.display()));
    }
    set_status(app, "failed", &f.message, detail.trim_start());
    let state = app.state::<State>();
    state.starting.store(false, Ordering::SeqCst);
    let Some(url) = state.start_page.lock().unwrap().clone() else { return };
    if let Some(w) = current_window(app) {
        if w.url().map(|u| u.host_str() == Some("127.0.0.1")).unwrap_or(false) {
            let _ = w.navigate(url);
        }
        let _ = w.show();
    }
}

/// Stop the running engine, if any: close its stdin (it then stops gracefully), kill it after STOP_GRACE.
fn stop_child(state: &State) {
    let (stdin, child) = {
        let mut e = state.engine.lock().unwrap();
        (e.stdin.take(), e.child.take())
    };
    drop(stdin);
    let Some(mut child) = child else { return };
    let t = Instant::now();
    while t.elapsed() < STOP_GRACE {
        if let Ok(Some(s)) = child.try_wait() {
            log(&format!("engine stopped ({s}) {} ms after the stop request", t.elapsed().as_millis()));
            return;
        }
        thread::sleep(Duration::from_millis(50));
    }
    let _ = child.kill();
    let _ = child.wait();
    log("engine did not stop in time: killed");
}

/// Start (or restart) the engine in the background; the start page follows through `engine_status`.
fn begin_start(app: &AppHandle) {
    let state = app.state::<State>();
    if state.quitting.load(Ordering::SeqCst) || state.starting.swap(true, Ordering::SeqCst) {
        return;
    }
    let generation = state.generation.fetch_add(1, Ordering::SeqCst) + 1;
    set_status(app, "starting", "", "");
    let app = app.clone();
    thread::spawn(move || {
        stop_child(&app.state::<State>()); // a restart: the old engine, if it still runs, goes first
        match start_engine(&app, generation) {
            Ok(()) => {
                let st = app.state::<State>();
                st.starting.store(false, Ordering::SeqCst);
                set_status(&app, "running", "", "");
            }
            Err(f) => show_failure(&app, &f),
        }
    });
}

fn start_engine(app: &AppHandle, generation: u64) -> Result<(), Failure> {
    let state = app.state::<State>();
    let engine_dir = engine_dir(app).map_err(|e| Failure::new("Resink Catalog could not find its engine.", e))?;
    let mut cmd = engine_command(&engine_dir)?;
    let mut child =
        cmd.spawn().map_err(|e| Failure::new("The catalog engine could not be started.", e.to_string()))?;
    log(&format!("engine spawned pid {}", child.id()));
    let stdout = child.stdout.take().unwrap();
    let stderr = child.stderr.take().unwrap();
    let tail = Arc::new(Mutex::new(Vec::<String>::new()));
    {
        let tail = tail.clone();
        thread::spawn(move || {
            for line in BufReader::new(stderr).lines().map_while(Result::ok) {
                engine_log(&line);
                let mut t = tail.lock().unwrap();
                t.push(line);
                let n = t.len();
                if n > TAIL_LINES {
                    t.drain(..n - TAIL_LINES);
                }
            }
        });
    }
    let (tx, rx) = mpsc::channel::<String>();
    thread::spawn(move || {
        let mut lines = BufReader::new(stdout).lines().map_while(Result::ok);
        if let Some(first) = lines.next() {
            let _ = tx.send(first); // carries the token: handed over, never logged
        }
        for line in lines {
            engine_log(&line);
        }
    });
    {
        let mut e = state.engine.lock().unwrap();
        e.stdin = child.stdin.take();
        e.child = Some(child);
    }
    let tail_text = {
        let tail = tail.clone();
        move || tail.lock().unwrap().join("\n")
    };
    let exit_status = |state: &State| -> String {
        let mut e = state.engine.lock().unwrap();
        match e.child.as_mut().map(|c| c.try_wait()) {
            Some(Ok(Some(s))) => format!("The engine exited ({s})."),
            _ => String::new(),
        }
    };
    let deadline = Instant::now() + START_TIMEOUT;
    let first = loop {
        match rx.recv_timeout(Duration::from_millis(100)) {
            Ok(line) => break line,
            Err(mpsc::RecvTimeoutError::Disconnected) => {
                thread::sleep(Duration::from_millis(300)); // let stderr arrive
                let t = tail_text();
                let message = match plain_reason(&t) {
                    Some(r) => format!("The catalog engine could not start: {r}"),
                    None => "The catalog engine could not start.".to_string(),
                };
                return Err(Failure::new(message, format!("{}\n\n{t}", exit_status(&state))));
            }
            Err(mpsc::RecvTimeoutError::Timeout) if Instant::now() > deadline => {
                return Err(Failure::new(
                    format!("The catalog engine did not start within {} seconds.", START_TIMEOUT.as_secs()),
                    tail_text(),
                ));
            }
            Err(_) => {}
        }
    };
    let Some((port, token)) = parse_listen_line(&first) else {
        return Err(Failure::new("The catalog engine started, but not as this app expects.", tail_text()));
    };
    state.port.store(port, Ordering::SeqCst);
    log(&format!("engine listening on port {port}"));
    while !healthy(port) {
        if Instant::now() > deadline {
            return Err(Failure::new("The catalog engine started, but does not answer.", tail_text()));
        }
        thread::sleep(Duration::from_millis(50));
    }
    log("engine healthy");
    if state.quitting.load(Ordering::SeqCst) {
        return Ok(());
    }
    open_ui_window(app, port, &token)?;
    // watch for the engine dying under us
    let app2 = app.clone();
    thread::spawn(move || loop {
        thread::sleep(Duration::from_millis(500));
        let st = app2.state::<State>();
        if st.quitting.load(Ordering::SeqCst) || st.generation.load(Ordering::SeqCst) != generation {
            return;
        }
        let status = {
            let mut e = st.engine.lock().unwrap();
            match e.child.as_mut().map(|c| c.try_wait()) {
                Some(Ok(Some(s))) => Some(s),
                _ => None,
            }
        };
        if let Some(s) = status {
            log(&format!("engine exited unexpectedly: {s}"));
            thread::sleep(Duration::from_millis(300)); // let stderr arrive
            show_failure(
                &app2,
                &Failure::new(
                    "The catalog engine stopped unexpectedly. Your tables keep their last finished version. \
                     If an import was running, it did not finish: import that file again.",
                    format!("The engine exited ({s}).\n\n{}", tail_text()),
                ),
            );
            return;
        }
    });
    Ok(())
}

/// Where a navigation in our windows may go. Our own start page, about:blank (WebView2 loads it on its own), the
/// engine's pages, and the engine's blob: URLs (a CSV download) stay inside. An outside http or https address (a
/// link the user clicked, the cloud sign-in page) opens in the system browser instead, never in our window.
/// Everything else (file:, javascript:, other schemes) is refused.
fn allowed_navigation(app: &AppHandle, url: &Url) -> bool {
    // test hook (desktop checks): let one other local origin load, to show that it gets no shell function
    if let Ok(p) = std::env::var("RESINK_DESKTOP_TEST_FOREIGN_PORT") {
        if url.scheme() == "http" && url.host_str() == Some("127.0.0.1") && url.port().map(|x| x.to_string()) == Some(p) {
            return true;
        }
    }
    match classify(url, app.state::<State>().port.load(Ordering::SeqCst)) {
        Target::Inside => true,
        Target::Browser => {
            open_in_browser(url);
            false
        }
        Target::Refused => {
            log(&format!("navigation refused: {}:", url.scheme()));
            false
        }
    }
}

#[derive(Debug, PartialEq)]
enum Target {
    Inside,
    Browser,
    Refused,
}

/// The engine's own pages: exactly http://127.0.0.1:<the running engine's port>.
fn engine_page(url: &Url, port: u16) -> bool {
    url.scheme() == "http" && url.host_str() == Some("127.0.0.1") && port != 0 && url.port() == Some(port)
}

fn classify(url: &Url, port: u16) -> Target {
    let engine_origin = |u: &Url| {
        u.scheme() == "http" && u.host_str() == Some("127.0.0.1") && port != 0 && u.port() == Some(port)
    };
    let own = url.scheme() == "tauri" || url.host_str() == Some("tauri.localhost") || url.as_str() == "about:blank";
    if own || engine_origin(url) {
        return Target::Inside;
    }
    if url.scheme() == "blob" {
        // blob:http://127.0.0.1:<port>/<uuid>, made by the engine's page
        return match Url::parse(url.path()) {
            Ok(inner) if engine_origin(&inner) => Target::Inside,
            _ => Target::Refused,
        };
    }
    let loopback = matches!(url.host_str(), Some("127.0.0.1" | "localhost" | "[::1]"));
    if matches!(url.scheme(), "http" | "https") && url.host_str().is_some() && !loopback {
        return Target::Browser;
    }
    Target::Refused
}

fn open_in_browser(url: &Url) {
    // the host only: a sign-in URL carries a one-time state and challenge, which stay out of the log
    log(&format!("opened in the system browser: {}://{}", url.scheme(), url.host_str().unwrap_or("")));
    if let Err(e) = tauri_plugin_opener::open_url(url.as_str(), None::<&str>) {
        log(&format!("could not open the system browser: {e}"));
    }
}

/// window.open() and target="_blank" links: never a second webview. Outside addresses go to the system browser.
fn new_window(app: &AppHandle, url: &Url) {
    match classify(url, app.state::<State>().port.load(Ordering::SeqCst)) {
        Target::Browser => open_in_browser(url),
        Target::Inside => log("new window refused: an own page asked for a second window"),
        Target::Refused => log(&format!("new window refused: {}:", url.scheme())),
    }
}

/// A download (Download CSV): saved to the Downloads folder under its own name, never over an existing file, then
/// shown in the file manager.
fn download_destination(dir: &Path, suggested: &Path) -> PathBuf {
    let name = suggested.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_default();
    let name = if name.is_empty() { "download".to_string() } else { name };
    let (stem, ext) = match name.rsplit_once('.') {
        Some((s, e)) if !s.is_empty() => (s.to_string(), format!(".{e}")),
        _ => (name.clone(), String::new()),
    };
    let mut p = dir.join(&name);
    let mut i = 1;
    while p.exists() {
        p = dir.join(format!("{stem} ({i}){ext}"));
        i += 1;
    }
    p
}

/// WebKitGTK's GTK 3 API (webkit2gtk-4.1, the one Tauri uses) takes and gives the download destination as a file://
/// URI, not a path. WebKitGTK 2.50 does not even ask (no decide-destination, so no Requested event): it saves into
/// the XDG Downloads folder itself (created on download-started if missing), never over an existing file
/// ("name (1).csv"), and Finished then carries a URI.
fn for_the_webview(p: PathBuf) -> PathBuf {
    if cfg!(target_os = "linux") {
        if let Ok(u) = Url::from_file_path(&p) {
            return PathBuf::from(u.as_str());
        }
    }
    p
}

fn from_the_webview(p: PathBuf) -> PathBuf {
    let s = p.to_string_lossy();
    if s.starts_with("file://") {
        if let Some(path) = Url::parse(&s).ok().and_then(|u| u.to_file_path().ok()) {
            return path;
        }
    }
    p
}

/// A UI window replaces the current one (the start window, or the UI window of an engine that was restarted). Its
/// initialization script runs before the page's own scripts on every load, and only hands the token to the engine's
/// origin.
fn open_ui_window(app: &AppHandle, port: u16, token: &str) -> Result<(), Failure> {
    if token.is_empty() || !token.chars().all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_') {
        return Err(Failure::new("The catalog engine started, but not as this app expects.", "unexpected token"));
    }
    let origin = format!("http://127.0.0.1:{port}");
    let script = format!(
        "if (location.origin === '{origin}') {{ try {{ sessionStorage.setItem('rc_token', '{token}'); }} catch (e) {{}} }}"
    );
    // The one shell function a page gets: window.resinkDesktop.pickPath, defined only on the engine's origin. What
    // enforces it is not this script but the capability below (IPC from http://127.0.0.1:<this port> only, to
    // pick_path only) and pick_path's own check of the calling page.
    let script = format!(
        "{script}\nif (location.origin === '{origin}') {{ Object.defineProperty(window, 'resinkDesktop', {{ value: \
         Object.freeze({{ pickPath: (kind) => window.__TAURI_INTERNALS__.invoke('pick_path', {{ kind }}) }}), \
         writable: false, configurable: false }}); }}"
    );
    let script = match std::env::var("RESINK_DESKTOP_TEST_PROBE") {
        Ok(_) => format!("{script}\n{}", probe_script(&origin)),
        Err(_) => script,
    };
    grant_engine_page(app, port);
    app.state::<State>().wait_for_start_window();
    let prev = current_window(app);
    let (pos, size) = match &prev {
        Some(w) => (w.outer_position().ok(), w.inner_size().ok().zip(w.scale_factor().ok())),
        None => (None, None),
    };
    let state = app.state::<State>();
    let label = format!("ui-{}", state.windows.fetch_add(1, Ordering::SeqCst) + 1);
    let nav = app.clone();
    let url = Url::parse(&format!("{origin}/")).unwrap();
    let mut b = WebviewWindowBuilder::new(app, &label, WebviewUrl::External(url))
        .title("Resink Catalog")
        .min_inner_size(720.0, 480.0)
        .initialization_script(&script)
        .on_navigation(move |url| allowed_navigation(&nav, url))
        .on_new_window({
            let app = app.clone();
            move |url, _features| {
                new_window(&app, &url);
                tauri::webview::NewWindowResponse::Deny
            }
        })
        .on_download({
            let app = app.clone();
            move |_webview, event| match event {
                tauri::webview::DownloadEvent::Requested { url, destination } => {
                    if classify(&url, app.state::<State>().port.load(Ordering::SeqCst)) != Target::Inside {
                        log(&format!("download refused: {}:", url.scheme()));
                        return false;
                    }
                    let Ok(dir) = app.path().download_dir() else {
                        log("download refused: no Downloads folder");
                        return false;
                    };
                    let _ = std::fs::create_dir_all(&dir);
                    *destination = for_the_webview(download_destination(&dir, destination));
                    true
                }
                tauri::webview::DownloadEvent::Finished { path, success, .. } => {
                    let path = path.map(from_the_webview);
                    let name = path.as_ref().and_then(|p| p.file_name()).map(|n| n.to_string_lossy().into_owned());
                    log(&format!("download finished: {} ({})", name.unwrap_or_default(), if success { "saved" } else { "failed" }));
                    if let (true, Some(p)) = (success, path) {
                        let _ = tauri_plugin_opener::reveal_item_in_dir(p);
                    }
                    true
                }
                _ => true,
            }
        })
        .on_document_title_changed(|_w, title| {
            if std::env::var("RESINK_DESKTOP_TEST_PROBE").is_ok() && (title.starts_with("rc-probe:") || title.starts_with("rc-dropped:")) {
                // Test builds only: the probe reports the injected paths whole, so the check can compare them.
                log_whole(&format!("page title: {title}"));
            }
        })
        .on_page_load(|_w, p| {
            if p.event() == PageLoadEvent::Finished && p.url().host_str() == Some("127.0.0.1") {
                log("ui page loaded");
            }
        });
    b = match size {
        Some((s, f)) => b.inner_size(s.width as f64 / f, s.height as f64 / f),
        None => b.inner_size(1280.0, 860.0),
    };
    if let Some(p) = pos {
        b = b.position(p.x as f64, p.y as f64);
    }
    let _window = b.build().map_err(|e| Failure::new("Resink Catalog could not open its window.", e.to_string()))?;
    // Sign in (push) calls window.open() once the engine has the sign-in URL, after an await: WebKitGTK then no
    // longer counts the click and drops the popup before on_new_window sees it. Let it through: on_new_window still
    // denies every second window and only hands outside http(s) to the system browser.
    #[cfg(target_os = "linux")]
    let dl_app = app.clone();
    #[cfg(target_os = "linux")]
    let _ = _window.with_webview(move |wv| {
        use webkit2gtk::{DownloadExt, SettingsExt, WebContextExt, WebViewExt};
        let view = wv.inner();
        if let Some(s) = WebViewExt::settings(&view) {
            s.set_javascript_can_open_windows_automatically(true);
        }
        // wry reports a failed download without its reason; WebKit has it. Once per process: the context is shared
        // by every UI window.
        static WATCHING_DOWNLOADS: AtomicBool = AtomicBool::new(false);
        if let Some(ctx) = view.context() {
            if !WATCHING_DOWNLOADS.swap(true, Ordering::SeqCst) {
                ctx.connect_download_started(move |_, d| {
                    // WebKit opens its file in the Downloads folder without asking; a missing folder (deleted, or a
                    // fresh account) fails the download as "Load request cancelled"
                    if let Ok(dir) = dl_app.path().download_dir() {
                        let _ = std::fs::create_dir_all(dir);
                    }
                    d.connect_failed(|d, e| {
                        let dest = d.destination().map(|x| x.to_string()).unwrap_or_default();
                        let form = if dest.starts_with("file://") { "a file URI" } else if dest.is_empty() { "none" } else { "a path" };
                        log(&format!("download failed in the webview: {e} (destination given as {form})"));
                    });
                });
            }
        }
    });
    // files and folders dropped on the window: the paths go to the engine's page as an event; the webview itself
    // never sees the drop (Tauri's native drop handler is on), so a drop cannot navigate the window
    {
        let app = app.clone();
        let w = _window.clone();
        _window.on_window_event(move |e| {
            if let tauri::WindowEvent::DragDrop(tauri::DragDropEvent::Drop { paths, .. }) = e {
                deliver_dropped(&app, &w, paths);
            }
        });
    }
    if let Ok(json) = std::env::var("RESINK_DESKTOP_TEST_DROP") {
        // test hook: the same delivery as a real drop, 3 s after the window opened
        let (app, w) = (app.clone(), _window.clone());
        thread::spawn(move || {
            thread::sleep(Duration::from_secs(3));
            if let Ok(paths) = serde_json::from_str::<Vec<PathBuf>>(&json) {
                deliver_dropped(&app, &w, &paths);
            }
        });
    }
    *state.current.lock().unwrap() = label;
    if let Some(w) = prev {
        let _ = w.destroy();
    }
    let app2 = app.clone();
    thread::spawn(move || {
        thread::sleep(Duration::from_millis(1500)); // destroying a window takes effect on the event loop
        let mut labels: Vec<String> = app2.webview_windows().keys().cloned().collect();
        labels.sort();
        log(&format!("windows open: {} ({})", labels.len(), labels.join(", ")));
    });
    Ok(())
}

/// The engine's page (only it: see grant_engine_page) may call pick_path, once per running engine port.
fn grant_engine_page(app: &AppHandle, port: u16) {
    static GRANTED: Mutex<Vec<u16>> = Mutex::new(Vec::new());
    let mut granted = GRANTED.lock().unwrap();
    if granted.contains(&port) {
        return;
    }
    let cap = tauri::ipc::CapabilityBuilder::new(format!("engine-page-{port}"))
        .remote(format!("http://127.0.0.1:{port}"))
        .local(false)
        .window("ui-*")
        .permission("allow-pick-path");
    match app.add_capability(cap) {
        Ok(()) => granted.push(port),
        Err(e) => log(&format!("could not allow the folder and file picker: {e}")),
    }
}

/// The file types the engine reads (readers.py): Excel, CSV, Parquet, SQLite.
const DATA_FILES: &[&str] = &["xlsx", "xlsm", "csv", "tsv", "txt", "parquet", "sqlite", "sqlite3", "db", "db3"];
const DATA_FILES_LABEL: &str = "Excel, CSV, Parquet or SQLite";

/// window.resinkDesktop.pickPath("folder" | "file"): the system's own window; the chosen path, or null when
/// cancelled. It only returns a path: reading the file is the engine's business, through its own API.
#[tauri::command]
async fn pick_path(webview: tauri::Webview, kind: String) -> Result<Option<String>, String> {
    let port = webview.app_handle().state::<State>().port.load(Ordering::SeqCst);
    match webview.url() {
        Ok(u) if engine_page(&u, port) => {}
        _ => {
            log("pick_path refused: the calling page is not the engine's");
            return Err("not allowed".into());
        }
    }
    let folder = match kind.as_str() {
        "folder" => true,
        "file" => false,
        _ => return Err("kind must be \"folder\" or \"file\"".into()),
    };
    let hook = if folder { "RESINK_DESKTOP_TEST_PICK_FOLDER" } else { "RESINK_DESKTOP_TEST_PICK_FILE" };
    let picked = if let Ok(answer) = std::env::var(hook) {
        (answer != "cancel").then(|| PathBuf::from(answer)) // test hook: the dialog's answer, injected
    } else {
        use tauri_plugin_dialog::DialogExt;
        let d = webview.dialog().file().set_parent(&webview.window());
        let p = if folder {
            d.set_title("Choose a folder with data files").blocking_pick_folder()
        } else {
            d.set_title("Choose a data file").add_filter(DATA_FILES_LABEL, DATA_FILES).blocking_pick_file()
        };
        p.and_then(|p| p.into_path().ok())
    };
    log(&format!("pick_path {kind}: {}", if picked.is_some() { "a path chosen" } else { "cancelled" }));
    Ok(picked.map(|p| p.to_string_lossy().into_owned()))
}

/// Dropped paths go to the page as `resink:paths-dropped` (detail: the paths), only while it is the engine's page.
fn deliver_dropped(app: &AppHandle, w: &tauri::WebviewWindow, paths: &[PathBuf]) {
    let port = app.state::<State>().port.load(Ordering::SeqCst);
    if !w.url().map(|u| engine_page(&u, port)).unwrap_or(false) {
        log("drop ignored: the window does not show the engine's page");
        return;
    }
    let list: Vec<String> = paths.iter().map(|p| p.to_string_lossy().into_owned()).collect();
    let detail = serde_json::to_string(&list).unwrap_or_else(|_| "[]".into());
    log(&format!("paths dropped: {}", list.len()));
    let _ = w.eval(&format!("window.dispatchEvent(new CustomEvent('resink:paths-dropped', {{ detail: {detail} }}));"));
}

/// Test hook (RESINK_DESKTOP_TEST_PROBE): on every page, try every way into the shell and write what came back into
/// the page title, which the shell logs. The desktop checks read it on all three systems, without WebDriver.
fn probe_script(engine_origin: &str) -> String {
    let foreign = std::env::var("RESINK_DESKTOP_TEST_FOREIGN_PORT").unwrap_or_default();
    format!(
        r#"window.addEventListener('resink:paths-dropped', (e) => {{ document.title = 'rc-dropped:' + JSON.stringify(e.detail); }});
window.addEventListener('load', () => setTimeout(async () => {{
  const t = (p) => p.then((r) => ({{ ok: r === undefined ? null : r }}), (e) => ({{ err: String(e).slice(0, 80) }}));
  const ipc = window.__TAURI_INTERNALS__;
  const inv = (c, a) => ipc ? t(ipc.invoke(c, a)) : Promise.resolve({{ err: 'no ipc' }});
  const out = {{ origin: location.origin, api: typeof window.resinkDesktop }};
  if (window.resinkDesktop) {{
    out.folder = await t(window.resinkDesktop.pickPath('folder'));
    out.file = await t(window.resinkDesktop.pickPath('file'));
    out.other = await t(window.resinkDesktop.pickPath('anything'));
  }}
  out.direct = await inv('pick_path', {{ kind: 'folder' }});
  out.restart = await inv('restart_engine', {{}});
  out.dialog = await inv('plugin:dialog|message', {{ message: 'x' }});
  out.fs = await inv('plugin:fs|read_text_file', {{ path: '/etc/hostname' }});
  document.title = 'rc-probe:' + JSON.stringify(out);
  if ('{foreign}' && location.origin === '{engine_origin}') setTimeout(() => {{ location.href = 'http://127.0.0.1:{foreign}/'; }}, 4000);
}}, 1500));"#
    )
}

/// The start page asks what to show.
#[tauri::command]
fn engine_status(state: tauri::State<'_, State>) -> Status {
    state.status.lock().unwrap().clone()
}

/// "Restart engine" on the start page.
#[tauri::command]
fn restart_engine(app: AppHandle) {
    log("restart requested");
    begin_start(&app);
}

fn open_logs(app: &AppHandle) -> Result<PathBuf, String> {
    let dir = app.path().app_log_dir().map_err(|e| e.to_string())?;
    std::fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
    let open = |n: &str| OpenOptions::new().create(true).append(true).open(dir.join(n));
    let _ = LOG.set(Mutex::new(open("desktop.log").map_err(|e| e.to_string())?));
    let _ = ENGINE_LOG.set(Mutex::new(open("engine.log").map_err(|e| e.to_string())?));
    let _ = LOG_DIR.set(dir.clone());
    Ok(dir)
}

/// The version installed at the path this app was started from, when it is not the running one.
fn newer_installed(app: &AppHandle) -> Option<String> {
    let state = app.state::<State>();
    let installed = state.installed.get()?;
    let v = std::fs::read_to_string(&installed.version_file).ok()?;
    let v = v.trim();
    (!v.is_empty() && v != app.package_info().version.to_string()).then(|| v.to_string())
}

/// After an upgrade while the app runs: say so once, and offer a restart into the new version.
fn check_for_upgrade(app: &AppHandle) {
    let Some(new) = newer_installed(app) else { return };
    let state = app.state::<State>();
    if state.quitting.load(Ordering::SeqCst) || state.upgrade_offered.swap(true, Ordering::SeqCst) {
        return;
    }
    let running = app.package_info().version.to_string();
    log(&format!("newer version installed: {new} (running {running}); restart offered"));
    // test hook (desktop/tests/checks.py): answer without the dialog, which a test cannot click on every system
    if let Ok(answer) = std::env::var("RESINK_DESKTOP_TEST_UPGRADE_ANSWER") {
        log(&format!("test: upgrade answer {answer}"));
        if answer == "restart" {
            restart_into_new_version(app);
        }
        return;
    }
    use tauri_plugin_dialog::{DialogExt, MessageDialogButtons, MessageDialogKind};
    let mut d = app
        .dialog()
        .message(format!(
            "Resink Catalog {new} is installed. This window still runs version {running}.\n\n\
             Restart to use the new version. Your tables stay as they are; a query or import that is running stops."
        ))
        .title("Resink Catalog was updated")
        .kind(MessageDialogKind::Info)
        .buttons(MessageDialogButtons::OkCancelCustom("Restart now".into(), "Later".into()));
    if let Some(w) = current_window(app) {
        d = d.parent(&w);
    }
    let app = app.clone();
    d.show(move |restart| {
        log(&format!("upgrade answer: {}", if restart { "restart" } else { "later" }));
        if restart {
            restart_into_new_version(&app);
        }
    });
}

/// Stop the engine, start the newly installed app (it waits until this process has exited, so the single-instance
/// check does not send it back here), and exit.
fn restart_into_new_version(app: &AppHandle) {
    let state = app.state::<State>();
    let Some(installed) = state.installed.get() else { return };
    if !state.quitting.swap(true, Ordering::SeqCst) {
        stop_child(&state);
    }
    match Command::new(&installed.exe).env(WAIT_FOR_PID_ENV, std::process::id().to_string()).spawn() {
        Ok(c) => log(&format!("restarting into the new version (pid {})", c.id())),
        Err(e) => log(&format!("could not start the new version: {e}")),
    }
    app.exit(0);
}

const UPGRADE_POLL: Duration = Duration::from_secs(10);
const WAIT_FOR_PID_ENV: &str = "RESINK_DESKTOP_WAIT_FOR_PID";

fn pid_alive(pid: u32) -> bool {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        Command::new("tasklist")
            .args(["/FI", &format!("PID eq {pid}"), "/NH", "/FO", "CSV"])
            .creation_flags(0x0800_0000)
            .output()
            .map(|o| String::from_utf8_lossy(&o.stdout).contains(&format!("\"{pid}\"")))
            .unwrap_or(false)
    }
    #[cfg(not(windows))]
    {
        Command::new("kill").args(["-0", &pid.to_string()]).stderr(Stdio::null()).status().map(|s| s.success()).unwrap_or(false)
    }
}

fn main() {
    T0.set(Instant::now()).ok();
    // started by an older version that is restarting into this one: let it exit first (at most 20 s)
    if let Some(pid) = std::env::var(WAIT_FOR_PID_ENV).ok().and_then(|v| v.parse::<u32>().ok()) {
        std::env::remove_var(WAIT_FOR_PID_ENV);
        let t = Instant::now();
        while pid_alive(pid) && t.elapsed() < Duration::from_secs(20) {
            thread::sleep(Duration::from_millis(100));
        }
    }
    let app = tauri::Builder::default()
        // first plugin, so a second instance is detected before anything else starts (plugin docs)
        .plugin(tauri_plugin_single_instance::init(|app, _argv, _cwd| {
            log("second instance started: focusing the existing window");
            if let Some(w) = current_window(app) {
                let _ = w.unminimize();
                let _ = w.show();
                let _ = w.set_focus();
            }
            check_for_upgrade(app); // opening the app after installing a new version lands here
        }))
        .manage(State {
            engine: Mutex::new(Engine::default()),
            port: AtomicU16::new(0),
            quitting: AtomicBool::new(false),
            starting: AtomicBool::new(false),
            generation: AtomicU64::new(0),
            windows: AtomicU64::new(0),
            current: Mutex::new("start".into()),
            start_page: Mutex::new(None),
            status: Mutex::new(Status { phase: "starting", message: String::new(), detail: String::new() }),
            start_window_ready: (Mutex::new(false), Condvar::new()),
            upgrade_offered: AtomicBool::new(false),
            installed: OnceLock::new(),
        })
        .plugin(tauri_plugin_dialog::init()) // the native "Restart now / Later" question; no page may call it
        .invoke_handler(tauri::generate_handler![engine_status, restart_engine, pick_path])
        .setup(|app| {
            let dir = open_logs(app.handle())?;
            log(&format!("shell {} starting, logs in {}", app.package_info().version, dir.display()));
            if let (Ok(exe), Ok(version_file)) = (
                std::env::current_exe(),
                app.path().resolve("app-version.txt", BaseDirectory::Resource),
            ) {
                let _ = app.state::<State>().installed.set(Installed { exe, version_file });
                let handle = app.handle().clone();
                thread::spawn(move || loop {
                    thread::sleep(UPGRADE_POLL);
                    check_for_upgrade(&handle);
                });
            }
            // the engine first: its start (about 1.5 s) overlaps the webview's set-up
            begin_start(app.handle());
            // test hook: a slow webview set-up (the first WebView2 start on Windows takes 5-7 s), see checks.py
            if let Some(ms) = std::env::var("RESINK_DESKTOP_TEST_WINDOW_DELAY_MS").ok().and_then(|v| v.parse().ok()) {
                log(&format!("test: start window delayed by {ms} ms"));
                thread::sleep(Duration::from_millis(ms));
            }
            let nav = app.handle().clone();
            // the start window: "Starting…", or a plain error; only our own page and the engine are allowed
            let built = WebviewWindowBuilder::new(app, "start", WebviewUrl::App("index.html".into()))
                .title("Resink Catalog")
                .inner_size(1280.0, 860.0)
                .min_inner_size(720.0, 480.0)
                .on_navigation(move |url| allowed_navigation(&nav, url))
                .build();
            let state = app.state::<State>();
            if let Ok(w) = &built {
                log("start window created");
                *state.start_page.lock().unwrap() = w.url().ok().map(|mut u| {
                    u.set_query(None);
                    u.set_fragment(None);
                    u
                });
            }
            state.mark_start_window_ready(); // also when it failed: the UI window then opens on its own
            built?;
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building the application");
    app.run(|handle, event| {
        if let RunEvent::Exit = event {
            let state = handle.state::<State>();
            if !state.quitting.swap(true, Ordering::SeqCst) {
                stop_child(&state);
            }
            log("shell exit");
        }
    });
}

#[cfg(test)]
mod tests {
    /// The log folder holds no full path: what a person's folders and user name are stays out of it.
    #[test]
    fn log_lines_keep_names_but_never_full_paths() {
        use super::redact;
        assert_eq!(
            redact("shell 0.0.3 starting, logs in /home/ann/.local/share/ai.resink.catalog/logs"),
            "shell 0.0.3 starting, logs in …/logs"
        );
        assert_eq!(
            redact("FileExistsError: [Errno 17] File exists: '/Users/ann/My Data/home-is-a-file'"),
            "FileExistsError: [Errno 17] File exists: '…/home-is-a-file'"
        );
        assert_eq!(redact(r#"cannot read "C:\Users\Ann Ström\orders.csv" now"#), r#"cannot read "…/orders.csv" now"#);
        assert_eq!(redact(r"open C:/Users/ann/x.csv"), "open …/x.csv");
        assert_eq!(redact(r"at \\server\share\x.csv"), "at …/x.csv");
        assert_eq!(redact("GET http://127.0.0.1:8765/api/v1/tables 200, 1/3 done, a / b"), "GET http://127.0.0.1:8765/api/v1/tables 200, 1/3 done, a / b");
        assert_eq!(redact("pick_path folder: a path chosen"), "pick_path folder: a path chosen");
    }

    /// The file window offers exactly the endings the engine reads: readers.py's *_SUFFIXES sets (build-app.sh
    /// passes its path; without it, only the list itself is checked).
    #[test]
    fn the_file_window_offers_what_the_engine_reads() {
        use super::{DATA_FILES, DATA_FILES_LABEL};
        let mut ours: Vec<&str> = DATA_FILES.to_vec();
        ours.sort();
        for e in ["xlsx", "xlsm", "csv", "parquet", "sqlite"] {
            assert!(ours.contains(&e), "{e} is missing");
        }
        assert_eq!(DATA_FILES_LABEL, "Excel, CSV, Parquet or SQLite");
        let Ok(path) = std::env::var("RESINK_READERS_PY") else { return };
        let py = std::fs::read_to_string(&path).expect("readers.py");
        let mut engine: Vec<String> = py
            .lines()
            .filter(|l| l.split_whitespace().next().is_some_and(|w| w.ends_with("_SUFFIXES")) && l.contains("= {"))
            .flat_map(|l| {
                let set = &l[l.find('{').unwrap() + 1..l.find('}').unwrap()];
                set.split(',').map(|x| x.trim().trim_matches('"').trim_start_matches('.').to_string()).collect::<Vec<_>>()
            })
            .filter(|x| !x.is_empty())
            .collect();
        engine.sort();
        assert_eq!(ours, engine, "the file window's endings differ from readers.py");
    }

    use super::{parse_listen_line, plain_reason};

    #[test]
    fn parses_the_listen_line() {
        let l = "resink-catalog 0.0.3 listening on http://127.0.0.1:41234/#token=abc_DEF-123";
        assert_eq!(parse_listen_line(l), Some((41234, "abc_DEF-123".to_string())));
        assert_eq!(parse_listen_line("warning: something"), None);
    }

    #[test]
    fn where_navigations_go() {
        use super::{classify, Target};
        let u = |s: &str| tauri::Url::parse(s).unwrap();
        assert_eq!(classify(&u("http://127.0.0.1:4000/tables"), 4000), Target::Inside);
        assert_eq!(classify(&u("blob:http://127.0.0.1:4000/5d1f"), 4000), Target::Inside);
        assert_eq!(classify(&u("tauri://localhost/index.html"), 4000), Target::Inside);
        assert_eq!(classify(&u("https://accounts.resink.ai/v1/device/authorize?x=1"), 4000), Target::Browser);
        assert_eq!(classify(&u("http://example.com/"), 4000), Target::Browser);
        assert_eq!(classify(&u("http://127.0.0.1:5000/"), 4000), Target::Refused); // another local service
        assert_eq!(classify(&u("http://localhost:4000/"), 4000), Target::Refused);
        assert_eq!(classify(&u("blob:https://example.com/5d1f"), 4000), Target::Refused);
        assert_eq!(classify(&u("file:///etc/passwd"), 4000), Target::Refused);
        assert_eq!(classify(&u("javascript:alert(1)"), 4000), Target::Refused);
        assert_eq!(classify(&u("mailto:someone@example.com"), 4000), Target::Refused);
    }

    #[test]
    fn only_the_engine_page_may_pick_paths() {
        use super::engine_page;
        let u = |s: &str| tauri::Url::parse(s).unwrap();
        assert!(engine_page(&u("http://127.0.0.1:4000/sources?x=1"), 4000));
        for other in [
            "http://127.0.0.1:4001/",
            "http://localhost:4000/",
            "https://127.0.0.1:4000/",
            "http://[::1]:4000/",
            "tauri://localhost/index.html",
            "http://tauri.localhost/index.html",
            "https://example.com/",
            "file:///etc/hosts",
            "blob:http://127.0.0.1:4000/abc",
        ] {
            assert!(!engine_page(&u(other), 4000), "{other}");
        }
        assert!(!engine_page(&u("http://127.0.0.1:4000/"), 0), "no engine running");
    }

    #[test]
    fn download_paths_as_the_webview_wants_them() {
        use super::{for_the_webview, from_the_webview};
        let p = std::env::temp_dir().join("a b (1).csv");
        let w = for_the_webview(p.clone());
        if cfg!(target_os = "linux") {
            assert!(w.to_string_lossy().starts_with("file:///"));
            assert!(w.to_string_lossy().ends_with("/a%20b%20(1).csv"));
        }
        assert_eq!(from_the_webview(w), p);
        assert_eq!(from_the_webview(p.clone()), p);
    }

    #[test]
    fn downloads_never_overwrite() {
        use super::download_destination;
        let dir = std::env::temp_dir().join(format!("rc-dl-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let p = download_destination(&dir, std::path::Path::new("/x/result.csv"));
        assert_eq!(p, dir.join("result.csv"));
        std::fs::write(&p, "a").unwrap();
        assert_eq!(download_destination(&dir, std::path::Path::new("result.csv")), dir.join("result (1).csv"));
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn a_cli_error_line_is_the_plain_reason() {
        let t = "Traceback (most recent call last):\n  ...\nerror: the catalog is being restored; try again when it is done";
        assert_eq!(plain_reason(t).as_deref(), Some("The catalog is being restored; try again when it is done."));
        assert_eq!(plain_reason("Traceback ...\nValueError: x"), None);
    }
}
