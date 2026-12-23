// Resink Catalog desktop shell (trial). One window, one engine process:
// start the packaged engine with `serve --port 0 --no-browser`, read the URL it prints, wait for /healthz, show the
// existing web UI in the system webview, stop the engine on quit. A second launch focuses the first window.
//
// Security: the engine listens on 127.0.0.1 only and needs its token (unchanged product behaviour). The shell reads
// the token from the engine's first stdout line, passes it to the page in the URL fragment exactly like a browser
// link, and never writes it anywhere: the first line is not logged, URLs are never logged.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::fs::{File, OpenOptions};
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU16, Ordering};
use std::sync::mpsc;
use std::sync::{Arc, Mutex, OnceLock};
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use tauri::path::BaseDirectory;
use tauri::webview::PageLoadEvent;
use tauri::{AppHandle, Manager, RunEvent, Url, WebviewUrl, WebviewWindowBuilder};

const START_TIMEOUT: Duration = Duration::from_secs(90); // first start on a cold disk, antivirus scanning, ...
const STOP_GRACE: Duration = Duration::from_secs(6);

static T0: OnceLock<Instant> = OnceLock::new();
static LOG: OnceLock<Mutex<File>> = OnceLock::new();
static ENGINE_LOG: OnceLock<Mutex<File>> = OnceLock::new();

fn ms() -> u128 {
    T0.get().map(|t| t.elapsed().as_millis()).unwrap_or(0)
}

/// desktop.log: timings and lifecycle, never a URL or the token.
fn log(msg: &str) {
    let now = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_millis()).unwrap_or(0);
    let line = format!("{now} +{}ms {msg}\n", ms());
    if let Some(f) = LOG.get() {
        let _ = f.lock().map(|mut f| f.write_all(line.as_bytes()));
    }
    eprint!("{line}");
}

fn engine_log(line: &str) {
    if let Some(f) = ENGINE_LOG.get() {
        let _ = f.lock().map(|mut f| writeln!(f, "{line}"));
    }
}

#[derive(Default)]
struct Engine {
    child: Option<Child>,
    stdin: Option<ChildStdin>, // held open for the engine's life; closing it tells the engine to stop
    stderr_tail: Arc<Mutex<Vec<String>>>,
}

struct State {
    engine: Mutex<Engine>,
    port: AtomicU16,
    quitting: AtomicBool,
    start_page: Mutex<Option<Url>>,
}

/// The engine folder ships as a resource: PyInstaller onedir (`engine/resink-catalog-engine`) or a relocatable
/// Python with the wheel installed (`engine/python/...` plus `engine/desktop_entry.py`).
fn engine_command(engine_dir: &Path) -> Result<Command, String> {
    let exe = engine_dir.join(if cfg!(windows) { "resink-catalog-engine.exe" } else { "resink-catalog-engine" });
    let py = if cfg!(windows) { engine_dir.join("python").join("python.exe") } else { engine_dir.join("python/bin/python3") };
    let mut cmd = if exe.is_file() {
        Command::new(exe)
    } else if py.is_file() {
        let mut c = Command::new(py);
        c.arg("-I").arg(engine_dir.join("desktop_entry.py"));
        c
    } else {
        return Err(format!("The catalog engine is missing from {}. Reinstall Resink Catalog.", engine_dir.display()));
    };
    cmd.args(["serve", "--port", "0", "--no-browser"])
        .env("RESINK_DESKTOP_STDIN_WATCH", "1")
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

/// `resink-catalog <version> listening on http://127.0.0.1:<port>/#token=<token>`
fn parse_listen_line(line: &str) -> Option<(u16, String)> {
    let rest = &line[line.find("http://127.0.0.1:")? + "http://127.0.0.1:".len()..];
    let (port, rest) = rest.split_once('/')?;
    let token = rest.strip_prefix("#token=")?.split_whitespace().next()?;
    Some((port.parse().ok()?, token.to_string()))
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

fn show_error(app: &AppHandle, msg: &str) {
    log(&format!("error shown: {}", msg.lines().next().unwrap_or("")));
    let state = app.state::<State>();
    let Some(mut url) = state.start_page.lock().unwrap().clone() else { return };
    url.query_pairs_mut().clear().append_pair("error", msg);
    if let Some(w) = app.get_webview_window("main") {
        let _ = w.navigate(url);
        let _ = w.show();
    }
}

fn start_engine(app: AppHandle) -> Result<(), String> {
    let state = app.state::<State>();
    let engine_dir = app.path().resolve("engine", BaseDirectory::Resource).map_err(|e| e.to_string())?;
    let mut cmd = engine_command(&engine_dir)?;
    let mut child = cmd.spawn().map_err(|e| format!("Could not start the catalog engine: {e}"))?;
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
                if n > 20 {
                    t.drain(..n - 20);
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
        e.stderr_tail = tail.clone();
        e.child = Some(child);
    }
    let why = |prefix: &str| {
        let t = tail.lock().unwrap().join("\n");
        if t.is_empty() { prefix.to_string() } else { format!("{prefix}\n\n{t}") }
    };
    let deadline = Instant::now() + START_TIMEOUT;
    let first = loop {
        match rx.recv_timeout(Duration::from_millis(100)) {
            Ok(line) => break line,
            Err(mpsc::RecvTimeoutError::Disconnected) => {
                thread::sleep(Duration::from_millis(300)); // let stderr arrive
                return Err(why("The catalog engine stopped while starting."));
            }
            Err(mpsc::RecvTimeoutError::Timeout) if Instant::now() > deadline => {
                return Err(why("The catalog engine did not start in time."));
            }
            Err(_) => {}
        }
    };
    let Some((port, token)) = parse_listen_line(&first) else {
        return Err(why("The catalog engine printed something unexpected while starting."));
    };
    state.port.store(port, Ordering::SeqCst);
    log(&format!("engine listening on port {port}"));
    while !healthy(port) {
        if Instant::now() > deadline {
            return Err(why("The catalog engine does not answer."));
        }
        thread::sleep(Duration::from_millis(50));
    }
    log("engine healthy");
    let url = Url::parse(&format!("http://127.0.0.1:{port}/#token={token}")).map_err(|e| e.to_string())?;
    let w = app.get_webview_window("main").ok_or("no window")?;
    w.navigate(url).map_err(|e| e.to_string())?;
    // watch for the engine dying under us
    let app2 = app.clone();
    thread::spawn(move || loop {
        thread::sleep(Duration::from_millis(500));
        let st = app2.state::<State>();
        if st.quitting.load(Ordering::SeqCst) {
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
            show_error(
                &app2,
                &format!(
                    "The catalog engine stopped unexpectedly ({s}). Your data stays on disk; \
                     close this window and open Resink Catalog again."
                ),
            );
            return;
        }
    });
    Ok(())
}

fn stop_engine(app: &AppHandle) {
    let state = app.state::<State>();
    if state.quitting.swap(true, Ordering::SeqCst) {
        return;
    }
    let mut e = state.engine.lock().unwrap();
    drop(e.stdin.take()); // end of file on the engine's stdin: it shuts down gracefully
    let Some(mut child) = e.child.take() else { return };
    let t = Instant::now();
    while t.elapsed() < STOP_GRACE {
        if let Ok(Some(s)) = child.try_wait() {
            log(&format!("engine stopped ({s}) {} ms after quit", t.elapsed().as_millis()));
            return;
        }
        thread::sleep(Duration::from_millis(50));
    }
    let _ = child.kill();
    let _ = child.wait();
    log("engine did not stop in time: killed");
}

fn open_logs(app: &AppHandle) -> Result<PathBuf, String> {
    let dir = app.path().app_log_dir().map_err(|e| e.to_string())?;
    std::fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
    let open = |n: &str| OpenOptions::new().create(true).append(true).open(dir.join(n));
    let _ = LOG.set(Mutex::new(open("desktop.log").map_err(|e| e.to_string())?));
    let _ = ENGINE_LOG.set(Mutex::new(open("engine.log").map_err(|e| e.to_string())?));
    Ok(dir)
}

fn main() {
    T0.set(Instant::now()).ok();
    let app = tauri::Builder::default()
        // first plugin, so a second instance is detected before anything else starts (plugin docs)
        .plugin(tauri_plugin_single_instance::init(|app, _argv, _cwd| {
            log("second instance started: focusing the existing window");
            if let Some(w) = app.get_webview_window("main") {
                let _ = w.unminimize();
                let _ = w.show();
                let _ = w.set_focus();
            }
        }))
        .manage(State {
            engine: Mutex::new(Engine::default()),
            port: AtomicU16::new(0),
            quitting: AtomicBool::new(false),
            start_page: Mutex::new(None),
        })
        .setup(|app| {
            let dir = open_logs(app.handle())?;
            log(&format!("shell {} starting, logs in {}", app.package_info().version, dir.display()));
            let handle = app.handle().clone();
            let nav = app.handle().clone();
            let w = WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
                .title("Resink Catalog")
                .inner_size(1280.0, 860.0)
                .min_inner_size(720.0, 480.0)
                // only our own start page and the engine on its port; anything else is refused
                .on_navigation(move |url| {
                    let port = nav.state::<State>().port.load(Ordering::SeqCst);
                    let own = url.scheme() == "tauri" || url.host_str() == Some("tauri.localhost");
                    let engine = url.scheme() == "http"
                        && url.host_str() == Some("127.0.0.1")
                        && port != 0
                        && url.port() == Some(port);
                    if !(own || engine) {
                        log(&format!("navigation refused: {}://{}", url.scheme(), url.host_str().unwrap_or("")));
                    }
                    own || engine
                })
                .on_page_load(|_w, p| {
                    if p.event() == PageLoadEvent::Finished && p.url().host_str() == Some("127.0.0.1") {
                        log("ui page loaded"); // never the URL: its fragment carries the token
                    }
                })
                .build()?;
            *handle.state::<State>().start_page.lock().unwrap() = w.url().ok().map(|mut u| {
                u.set_fragment(None);
                u
            });
            thread::spawn(move || {
                if let Err(msg) = start_engine(handle.clone()) {
                    show_error(&handle, &msg);
                }
            });
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building the application");
    app.run(|handle, event| {
        if let RunEvent::Exit = event {
            stop_engine(handle);
            log("shell exit");
        }
    });
}

#[cfg(test)]
mod tests {
    use super::parse_listen_line;
    #[test]
    fn parses_the_listen_line() {
        let l = "resink-catalog 0.0.3 listening on http://127.0.0.1:41234/#token=abc_DEF-123";
        assert_eq!(parse_listen_line(l), Some((41234, "abc_DEF-123".to_string())));
        assert_eq!(parse_listen_line("warning: something"), None);
    }
}
