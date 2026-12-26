"""The desktop app's checks, as one script. Linux (in the test container, desktop/linux/run.sh) runs all of them; the
macOS and Windows CI jobs run the same script, which skips what needs Linux-only tools (WebDriver, xdotool).

It never touches ~/.resink-catalog: every run uses a fresh RESINK_CATALOG_HOME under --scratch.

  python3 checks.py --app APP --engine-dir DIR --install-dir DIR --fixtures DIR --out DIR [--only a,b]
                    [--upgrade-to B_INSTALLER --install-cmd 'CMD {}']

Results: OUT/results.json (one entry per check) and OUT/screens/*.png. Exit code 1 when any check failed.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

IS_LINUX = sys.platform.startswith("linux")
IS_MAC = sys.platform == "darwin"
IS_WIN = os.name == "nt"
IDENT = "ai.resink.catalog"

RESULTS: list[dict] = []
ARGS = None


def record(check: str, ok: bool | None, evidence: str, **data) -> None:
    status = "pass" if ok else ("fail" if ok is False else "info")
    RESULTS.append({"check": check, "result": status, "evidence": evidence, **data})
    print(f"[{status:4}] {check}: {evidence}", flush=True)
    save()


def save() -> None:
    out = Path(ARGS.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.json").write_text(json.dumps({"platform": platform_info(), "results": RESULTS}, indent=2))


def platform_info() -> dict:
    return {
        "system": platform.system(),
        "release": platform.release(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "cpus": os.cpu_count(),
    }


# ---------------------------------------------------------------- where things are


def log_dir() -> Path:
    if IS_LINUX:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
        return base / IDENT / "logs"
    if IS_MAC:
        return Path.home() / "Library/Logs" / IDENT
    return Path(os.environ["LOCALAPPDATA"]) / IDENT / "logs"


def webview_data_dirs() -> list[Path]:
    if IS_LINUX:
        return [Path.home() / ".local/share" / IDENT, Path.home() / ".cache" / IDENT]
    if IS_MAC:
        return [
            Path.home() / "Library/WebKit" / IDENT,
            Path.home() / "Library/Caches" / IDENT,
            Path.home() / "Library/Application Support" / IDENT,
        ]
    return [Path(os.environ["LOCALAPPDATA"]) / IDENT]


def desktop_log() -> list[str]:
    """desktop.log; the shell also prints every line of it to stderr, which App captures per launch, so those
    captures are read too (they are what is left if the log directory is not where log_dir() expects it)."""
    lines = []
    p = log_dir() / "desktop.log"
    if p.exists():
        lines += p.read_text(errors="replace").splitlines()
    caps = Path(ARGS.scratch) / "shell-logs"
    if caps.exists():
        for f in caps.glob("*.log"):
            lines += f.read_text(errors="replace").splitlines()
    return lines


def log_since(t_ms: float, pattern: str) -> tuple[int, str] | None:
    """First desktop.log line at or after t_ms (unix ms) matching pattern: (its unix ms, the line)."""
    for line in desktop_log():
        m = re.match(r"(\d+) \+\d+ms (.*)", line)
        if m and int(m.group(1)) >= t_ms - 5 and re.search(pattern, m.group(2)):
            return int(m.group(1)), m.group(2)
    return None


def logs_since(t_ms: float, pattern: str) -> list[str]:
    """Every desktop.log line at or after t_ms matching pattern (for evidence)."""
    out = []
    for line in desktop_log():
        m = re.match(r"(\d+) \+\d+ms (.*)", line)
        if m and int(m.group(1)) >= t_ms - 5 and re.search(pattern, m.group(2)):
            out.append(m.group(2))
    return out


def wait_log(t_ms: float, pattern: str, timeout: float = 120) -> tuple[int, str] | None:
    end = time.time() + timeout
    while time.time() < end:
        hit = log_since(t_ms, pattern)
        if hit:
            return hit
        time.sleep(0.05)
    return None


# ---------------------------------------------------------------- processes


def processes() -> list[dict]:
    """Our processes: the shell, WebKit helpers, the engine (by name or command line)."""
    out = []
    if IS_WIN:
        r = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "Get-CimInstance Win32_Process | Select-Object ProcessId,Name,CommandLine | ConvertTo-Json",
            ],
            capture_output=True,
            text=True,
        )
        for p in json.loads(r.stdout or "[]"):
            cmd = p.get("CommandLine") or p.get("Name") or ""
            out.append({"pid": p["ProcessId"], "cmd": cmd})
    else:
        r = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True)
        for line in r.stdout.splitlines():
            pid, _, cmd = line.strip().partition(" ")
            out.append({"pid": int(pid), "cmd": cmd.strip()})
    pat = re.compile(
        r"resink-catalog-desktop|resink-catalog-engine|WebKitWebProcess|WebKitNetworkProcess|msedgewebview2.*resink",
        re.I,
    )
    return [p for p in out if pat.search(p["cmd"]) and "checks.py" not in p["cmd"]]


def ours_left(home: Path | None = None) -> list[dict]:
    left = [p for p in processes() if "msedgewebview2" not in p["cmd"].lower() or IDENT in p["cmd"]]
    return left


def kill_all() -> None:
    for p in processes():
        try:
            os.kill(p["pid"], signal.SIGKILL if not IS_WIN else signal.SIGTERM)
        except OSError:
            pass
    time.sleep(0.5)


def pid_alive(pid: int) -> bool:
    if IS_WIN:
        r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True)
        return str(pid) in r.stdout
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:  # a zombie is dead for our purposes
        st = Path(f"/proc/{pid}/stat").read_text().split()[2] if IS_LINUX else ""
        return st != "Z"
    except OSError:
        return False


def wait_gone(pid: int, timeout: float) -> float | None:
    t = time.time()
    while time.time() - t < timeout:
        if not pid_alive(pid):
            return time.time() - t
        time.sleep(0.05)
    return None


def mem_kib(pid: int) -> dict:
    if IS_LINUX:
        d = {}
        try:
            for line in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines():
                k, _, v = line.partition(":")
                if k in ("Rss", "Pss"):
                    d[k.lower()] = int(v.split()[0])
        except OSError:
            pass
        return d
    if IS_MAC:
        r = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True)
        try:
            return {"rss": int(r.stdout.strip())}
        except ValueError:
            return {}
    r = subprocess.run(
        ["powershell", "-NoProfile", "-Command", f"(Get-Process -Id {pid}).WorkingSet64"],
        capture_output=True,
        text=True,
    )
    try:
        return {"rss": int(r.stdout.strip()) // 1024}
    except ValueError:
        return {}


# ---------------------------------------------------------------- catalog state


def lock_free(home: Path) -> bool:
    """True when nobody holds the catalog lock (we can take it exclusive), like `restore` checks."""
    lock = home / ".catalog.lock"
    if not lock.exists():
        return True
    fd = os.open(lock, os.O_RDWR)
    try:
        if IS_WIN:
            import msvcrt

            got = []
            try:
                for b in range(0, 65):
                    os.lseek(fd, b, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    got.append(b)
                return True
            except OSError:
                return False
            finally:
                for b in got:
                    os.lseek(fd, b, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        import fcntl

        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_UN)
            return True
        except OSError:
            return False
    finally:
        os.close(fd)


def sqlite_ok(home: Path) -> bool:
    import sqlite3

    con = sqlite3.connect(f"file:{home / 'catalog.db'}?mode=ro", uri=True)
    try:
        return con.execute("pragma integrity_check").fetchone()[0] == "ok"
    finally:
        con.close()


def mcp_session(home: Path, calls: list[tuple[str, dict]], timeout: float = 60) -> dict:
    """Run `<engine> mcp` on stdio the way Claude Code does (newline-delimited JSON-RPC): initialize, then calls."""
    env = dict(os.environ, RESINK_CATALOG_HOME=str(home))
    t0 = time.time()
    p = subprocess.Popen(
        ARGS.engine_cmd + ["mcp"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        text=True,
        bufsize=1,
    )
    out: dict = {"responses": []}

    def send(msg):
        p.stdin.write(json.dumps(msg) + "\n")
        p.stdin.flush()

    def recv(want_id):
        while True:
            line = p.stdout.readline()
            if not line:
                raise RuntimeError("mcp closed stdout: " + p.stderr.read()[-2000:])
            msg = json.loads(line)
            if msg.get("id") == want_id:
                return msg

    try:
        send(
            {
                "jsonrpc": "2.0",
                "id": 0,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "desktop-checks", "version": "0"},
                },
            }
        )
        init = recv(0)
        out["server"] = init.get("result", {}).get("serverInfo")
        out["init_s"] = round(time.time() - t0, 2)
        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        for i, (method, params) in enumerate(calls, start=1):
            send({"jsonrpc": "2.0", "id": i, "method": method, "params": params})
            out["responses"].append(recv(i))
    finally:
        try:
            p.stdin.close()
            p.wait(timeout=10)
        except Exception:
            p.kill()
    out["exit"] = p.returncode
    return out


def mcp_text(resp: dict) -> str:
    res = resp.get("result") or {}
    return " ".join(c.get("text", "") for c in res.get("content", []) if isinstance(c, dict)) or json.dumps(
        res.get("structuredContent") or resp.get("error")
    )


def table_counts(home: Path) -> dict:
    r = mcp_session(
        home,
        [
            ("tools/call", {"name": "query_sql", "arguments": {"sql": "select count(*) as n from data.orders"}}),
            ("tools/call", {"name": "query_sql", "arguments": {"sql": "select count(*) as n from data.events"}}),
        ],
    )
    nums = [re.findall(r"\d+", mcp_text(x)) for x in r["responses"]]
    return {"orders": nums[0][-1] if nums[0] else None, "events": nums[1][-1] if nums[1] else None}


def api(port: int, token: str, path: str, body: dict | None = None, timeout: float = 120):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST" if body is not None else "GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


# ---------------------------------------------------------------- the app


class App:
    def __init__(self, home: Path, tag: str, env_extra: dict | None = None):
        # a previous app still exiting (Windows takes a moment after a kill) would take this launch as its second
        # instance and only focus itself: start from a clean slate, before the clock starts
        end = time.time() + 15
        while ours_left() and time.time() < end:
            time.sleep(0.25)
        self.home = home
        self.tag = tag
        self.t_ms = time.time() * 1000
        logs = Path(ARGS.scratch) / "shell-logs"
        logs.mkdir(parents=True, exist_ok=True)
        self.out = open(logs / f"{tag}.log", "w")
        env = dict(os.environ, RESINK_CATALOG_HOME=str(home), **(env_extra or {}))
        self.p = subprocess.Popen(ARGS.app_cmd, env=env, stdout=self.out, stderr=subprocess.STDOUT)
        self.ready = None
        self.quit_method = "window close" if not IS_MAC else ""
        self.engine_pid = None
        self.port = None
        self.version = None
        self.spawned_s = self.window_s = None

    def wait_ready(self, timeout: float = 90) -> float | None:
        hit = wait_log(self.t_ms, r"ui page loaded|error shown", timeout)
        sp = log_since(self.t_ms, r"engine spawned pid (\d+)")
        if sp:
            self.engine_pid = int(re.search(r"pid (\d+)", sp[1]).group(1))
        v = log_since(self.t_ms, r"shell (\S+) starting")
        if v:
            self.version = re.search(r"shell (\S+) starting", v[1]).group(1)
        pt = log_since(self.t_ms, r"engine listening on port (\d+)")
        if pt:
            self.port = int(re.search(r"port (\d+)", pt[1]).group(1))
        w = log_since(self.t_ms, r"start window created")
        if sp and w:  # both in unix ms: how long after launch each happened
            self.spawned_s = (sp[0] - self.t_ms) / 1000
            self.window_s = (w[0] - self.t_ms) / 1000
        if not hit or "error shown" in hit[1]:
            return None
        self.ready = (hit[0] - self.t_ms) / 1000
        return self.ready

    def token(self) -> str:
        return (self.home / "token").read_text().strip()

    def quit(self, timeout: float = 15) -> bool:
        """A real window close, as a user does it."""
        if IS_LINUX:
            subprocess.run(["wmctrl", "-c", "Resink Catalog"], check=False)
        elif IS_MAC:  # a quit Apple Event, what Cmd+Q and logout send; falls back to SIGTERM if refused
            try:
                r = subprocess.run(
                    ["osascript", "-e", 'tell application "Resink Catalog" to quit'],
                    capture_output=True,
                    text=True,
                    timeout=20,
                )
                self.quit_method = "apple event" if r.returncode == 0 else f"osascript failed: {r.stderr.strip()[:120]}"
            except subprocess.TimeoutExpired:
                self.quit_method = "osascript timed out"
            if self.quit_method != "apple event":
                os.kill(self.p.pid, signal.SIGTERM)
                self.quit_method += "; SIGTERM instead"
        else:
            # WM_CLOSE to the main window (what clicking X sends)
            subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    f"(Get-Process -Id {self.p.pid}).CloseMainWindow() | Out-Null",
                ],
                check=False,
            )
        try:
            self.p.wait(timeout=timeout)
            return True
        except subprocess.TimeoutExpired:  # a later launch would only focus this one: kill it, and say so
            self.quit_method += "; did not exit, killed"
            self.kill()
            time.sleep(1)
            return False

    def kill(self) -> None:
        if IS_WIN:
            subprocess.run(["taskkill", "/F", "/PID", str(self.p.pid)], capture_output=True)
        else:
            os.kill(self.p.pid, signal.SIGKILL)
        self.p.wait()


def screenshot(name: str) -> str | None:
    d = Path(ARGS.out) / "screens"
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{name}.png"
    if IS_LINUX:
        r = subprocess.run(["import", "-window", "root", str(f)], capture_output=True)
    elif IS_MAC:
        r = subprocess.run(["screencapture", "-x", str(f)], capture_output=True)
    else:
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms,System.Drawing;"
            "$b=[System.Windows.Forms.Screen]::PrimaryScreen.Bounds;"
            "$i=New-Object System.Drawing.Bitmap $b.Width,$b.Height;"
            "$g=[System.Drawing.Graphics]::FromImage($i);$g.CopyFromScreen($b.Location,[System.Drawing.Point]::Empty,$b.Size);"
            f"$i.Save('{f}')"
        )
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True)
    return str(f) if r.returncode == 0 and f.exists() else None


def fresh_home(tag: str) -> Path:
    h = Path(ARGS.scratch) / f"home-{tag}"
    shutil.rmtree(h, ignore_errors=True)
    h.mkdir(parents=True)
    return h


def wipe_webview_data() -> None:
    for d in webview_data_dirs():
        if d.exists():
            for c in d.iterdir():
                if c.name != "logs":
                    shutil.rmtree(c, ignore_errors=True) if c.is_dir() else c.unlink()


def import_via_api(app: App) -> dict:
    data = str(Path(ARGS.fixtures) / "data")
    tok = app.token()
    api(app.port, tok, "/api/v1/roots", {"path": data})
    res = api(app.port, tok, "/api/v1/sources/import", {"root": data})
    q = api(app.port, tok, "/api/v1/query", {"sql": "select count(*) as n from data.orders"})
    return {"import": res if isinstance(res, list) else res, "query": q}


# ---------------------------------------------------------------- checks


def check_sizes():
    sizes = {}
    for f in ARGS.installers:
        sizes[f"{Path(f).parent.name}/{Path(f).name}"] = os.path.getsize(f)
    inst = Path(ARGS.install_dir)
    total = sum(f.stat().st_size for f in inst.rglob("*") if f.is_file() and not f.is_symlink())
    eng = Path(ARGS.engine_dir)
    if eng.name == "MacOS":  # macOS: the nested engine bundle, Contents/{MacOS,Frameworks,Resources}
        eng = eng.parent
    parts = {}
    for f in eng.rglob("*"):
        if f.is_file() and not f.is_symlink():
            rel = f.relative_to(eng).parts
            key = "/".join(rel[:2]) if rel[0] in ("_internal", "Frameworks", "Resources") and len(rel) > 1 else rel[0]
            parts[key] = parts.get(key, 0) + f.stat().st_size
    top = sorted(parts.items(), key=lambda kv: -kv[1])[:12]
    app_bin = os.path.getsize(ARGS.app_cmd[0]) if os.path.exists(ARGS.app_cmd[0]) else None
    record(
        "sizes",
        None,
        "installers "
        + ", ".join(f"{k} {v / 2**20:.1f} MiB" for k, v in sizes.items())
        + f"; installed {total / 2**20:.0f} MiB ({sum(1 for f in inst.rglob('*') if f.is_symlink())} symbolic links)"
        + f"; shell binary {app_bin and app_bin / 2**20:.1f} MiB",
        installers=sizes,
        installed_bytes=total,
        shell_bytes=app_bin,
        largest=[{"part": k, "mib": round(v / 2**20, 1)} for k, v in top],
        files=sum(1 for f in inst.rglob("*") if f.is_file()),
        links=sum(1 for f in inst.rglob("*") if f.is_symlink()),
    )


def check_selfcheck():
    t = time.time()
    r = subprocess.run(
        ARGS.engine_cmd + ["desktop-selfcheck"],
        capture_output=True,
        text=True,
        timeout=300,
        env=dict(os.environ, RESINK_CATALOG_HOME=str(fresh_home("selfcheck"))),
    )
    record(
        "engine libraries (DuckDB, PyArrow, PyIceberg) from the package",
        r.returncode == 0 and r.stdout.startswith("ok"),
        (r.stdout.strip() or r.stderr.strip()[-800:]) + f" ({time.time() - t:.1f}s)",
    )


def check_engine_alone():
    """Engine start without the shell: serve to /healthz, several runs."""
    times = []
    for i in range(ARGS.runs):
        home = fresh_home(f"engine-{i}")
        t = time.time()
        p = subprocess.Popen(
            ARGS.engine_cmd + ["serve", "--port", "0", "--no-browser"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=dict(os.environ, RESINK_CATALOG_HOME=str(home)),
        )
        line = p.stdout.readline()
        m = re.search(r"127\.0\.0\.1:(\d+)/", line)
        ok = False
        while m and time.time() - t < 120:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{m.group(1)}/healthz", timeout=1)
                ok = True
                break
            except Exception:
                time.sleep(0.02)
        times.append(round(time.time() - t, 2) if ok else None)
        p.terminate()
        p.wait(timeout=10)
    good = [x for x in times if x]
    record(
        "engine alone: start to healthy",
        len(good) == len(times),
        f"runs {times} s; median {statistics.median(good) if good else None} s",
        runs=times,
    )


def check_exit_with_parent():
    """`serve --exit-with-parent` without the app: closing stdin stops the engine gracefully (exit code 0, lock
    released), on every system, including Windows, where reading a pipe from a thread once hung the start."""
    home = fresh_home("exit-with-parent")
    p = subprocess.Popen(
        ARGS.engine_cmd + ["serve", "--port", "0", "--no-browser", "--exit-with-parent"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=dict(os.environ, RESINK_CATALOG_HOME=str(home)),
    )
    line = p.stdout.readline().decode(errors="replace")
    m = re.search(r"127\.0\.0\.1:(\d+)/", line)
    healthy = False
    t = time.time()
    while m and time.time() - t < 60:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{m.group(1)}/healthz", timeout=1)
            healthy = True
            break
        except Exception:
            time.sleep(0.05)
    t = time.time()
    p.stdin.close()
    try:
        code = p.wait(timeout=15)
    except subprocess.TimeoutExpired:
        p.kill()
        code = "did not stop"
    took = time.time() - t
    record(
        "engine alone: --exit-with-parent stops cleanly when stdin closes",
        healthy and code == 0 and took < 4.5 and lock_free(home),
        f"healthy {healthy}; exit code {code} after {took:.2f}s; lock released {lock_free(home)}",
    )


def check_start_times():
    first, later = [], []
    for i in range(ARGS.runs):  # first start: new catalog, no webview data
        wipe_webview_data()
        app = App(fresh_home(f"first-{i}"), f"first-{i}")
        first.append(app.wait_ready())
        app.quit()
        if first[-1] is None:  # no point in repeating a launch that does not work
            app.kill() if app.p.poll() is None else None
            record("launch to UI loaded", False, f"the app did not load the UI (run {i}); see shell-logs/first-{i}.log")
            return
    home = fresh_home("later")
    app = App(home, "later-seed")
    app.wait_ready()
    import_via_api(app)
    app.quit()
    order = []
    for i in range(ARGS.runs):
        app = App(home, f"later-{i}")
        later.append(app.wait_ready())
        order.append((app.spawned_s, app.window_s))
        app.quit()
    record(
        "engine starts before the window",
        all(a is not None and b is not None and a <= b for a, b in order),
        "engine spawned / start window created, seconds after launch: " + ", ".join(f"{a} / {b}" for a, b in order),
    )
    ok = all(x is not None for x in first + later)
    med = lambda xs: round(statistics.median([x for x in xs if x is not None]), 2) if any(xs) else None  # noqa: E731
    record(
        "launch to UI loaded",
        ok,
        f"first start (new catalog, no webview cache) {[round(x, 2) if x else x for x in first]} s, "
        f"median {med(first)}; "
        f"later starts (catalog with 2 tables) {[round(x, 2) if x else x for x in later]} s, median {med(later)}",
        first=first,
        later=later,
    )


def check_idle_memory():
    home = fresh_home("memory")
    app = App(home, "memory")
    app.wait_ready()
    import_via_api(app)
    time.sleep(ARGS.idle)
    rows = []
    for p in processes():
        m = mem_kib(p["pid"])
        name = (
            "engine"
            if "engine" in p["cmd"]
            else "WebKitWebProcess"
            if "WebKitWebProcess" in p["cmd"]
            else "WebKitNetworkProcess"
            if "WebKitNetworkProcess" in p["cmd"]
            else "shell"
        )
        rows.append({"name": name, "pid": p["pid"], **m})
    app.quit()
    txt = "; ".join(
        f"{r['name']} rss {r.get('rss', 0) / 1024:.0f} MiB" + (f" pss {r['pss'] / 1024:.0f} MiB" if "pss" in r else "")
        for r in rows
    )
    record(f"idle memory after {ARGS.idle}s (2 tables imported)", None, txt, processes=rows)


# the page is up: its main menu (the screens before and after the new look both have it, with Home)
UI_READY = "//nav[@aria-label='Main']//a[normalize-space()='Home']"


def old_look(d) -> bool:
    """The screens before the new look have a Tables entry in the main menu; the new look calls it Data."""
    return bool(d.find_elements("xpath", "//nav[@aria-label='Main']//a[normalize-space()='Tables']"))


def check_ui_webdriver():
    """Linux only: drive the real app in WebKitGTK through tauri-driver (WebKitWebDriver)."""
    from selenium import webdriver
    from selenium.webdriver.common.by import By
    from selenium.webdriver.common.keys import Keys
    from selenium.webdriver.common.options import ArgOptions
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.webdriver.support.ui import WebDriverWait

    home = fresh_home("ui")
    env = dict(os.environ, RESINK_CATALOG_HOME=str(home))
    drv = subprocess.Popen(
        [ARGS.tauri_driver, "--port", "4444"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=open(Path(ARGS.scratch) / "tauri-driver.log", "w"),
    )
    time.sleep(1.5)
    opts = ArgOptions()
    opts.set_capability("browserName", "wry")
    opts.set_capability("tauri:options", {"application": ARGS.app_cmd[0]})
    shots = {}
    steps = []
    d = None
    try:
        t = time.time()
        d = webdriver.Remote(command_executor="http://127.0.0.1:4444", options=opts)
        w = WebDriverWait(d, 90)

        def ui_window():
            # the app opens a start window, then the UI in a second window once the engine answers
            for h in d.window_handles:
                d.switch_to.window(h)
                if d.current_url.startswith("http://127.0.0.1:"):
                    return True
            return False

        WebDriverWait(d, 90, ignored_exceptions=(Exception,)).until(lambda _: ui_window())
        nav = lambda name: d.find_element(By.XPATH, f"//nav[@aria-label='Main']//a[normalize-space()='{name}']")  # noqa: E731

        def click(el, what):
            """WebKitWebDriver sometimes calls a visible element not interactable; then click it from the page."""
            try:
                el.click()
            except Exception as e:
                d.execute_script("arguments[0].click()", el)
                steps.append(f"{what}: native click refused ({type(e).__name__}), clicked from JS")

        def shot(name):
            f = Path(ARGS.out) / "screens" / f"{name}.png"
            f.parent.mkdir(parents=True, exist_ok=True)
            d.save_screenshot(str(f))
            shots[name] = str(f)

        w.until(EC.visibility_of_element_located((By.XPATH, UI_READY)))
        steps.append(f"the page up {time.time() - t:.1f}s after the WebDriver session was requested")
        old = old_look(d)
        assert "token" not in d.current_url, "the token stayed in the address"
        steps.append("token removed from the address bar")
        shot("1-home-empty")
        if old:
            nav("Folders").click()
            box = w.until(EC.element_to_be_clickable((By.ID, "folder-path")))
        else:  # Data, then Folders; in the app the folder is chosen in the system's window, or typed
            nav("Data").click()
            click(
                w.until(
                    EC.element_to_be_clickable((By.XPATH, "//nav[@aria-label='Data']//a[normalize-space()='Folders']"))
                ),
                "Folders",
            )
            click(
                w.until(EC.element_to_be_clickable((By.XPATH, "//button[normalize-space()='Type a path instead']"))),
                "Type a path instead",
            )
            box = w.until(EC.element_to_be_clickable((By.ID, "place-path")))
        box.send_keys(str(Path(ARGS.fixtures) / "data"))
        d.find_element(By.XPATH, "//button[normalize-space()='Propose' or normalize-space()='Find files']").click()
        w.until(EC.text_to_be_present_in_element((By.CSS_SELECTOR, "[role=status]"), "proposed" if old else "found"))
        steps.append("Folders: " + d.find_element(By.CSS_SELECTOR, "[role=status]").text)
        shot("2-folders-proposed")
        d.find_element(
            By.XPATH,
            "//button[starts-with(normalize-space(),'Import ') and contains(.,'pending')]"
            if old
            else "//button[starts-with(normalize-space(),'Import ') and contains(.,' file')]",
        ).click()
        w.until(EC.text_to_be_present_in_element((By.CSS_SELECTOR, "[role=status]"), "imported"))
        steps.append("Import: " + d.find_element(By.CSS_SELECTOR, "[role=status]").text)
        shot("3-folders-imported")
        nav("Tables" if old else "Data").click()
        ns = w.until(
            EC.element_to_be_clickable((By.XPATH, "//*[@role='tree']//button[starts-with(@aria-label,'data,')]"))
        )
        click(ns, "namespace in the tree")
        click(
            w.until(EC.element_to_be_clickable((By.XPATH, "//*[@role='tree']//a[normalize-space()='orders']"))), "table"
        )
        w.until(
            EC.visibility_of_element_located(
                (By.XPATH, "//*[self::h1 or self::h2][contains(.,'data.orders') or normalize-space()='orders']")
            )
        )
        steps.append("Tables: data.orders opened")
        shot("4-table-orders")
        try:
            d.find_element(
                By.XPATH, "//*[@role='tab'][normalize-space()='Sample rows' or normalize-space()='Rows']"
            ).click()
            w.until(EC.visibility_of_element_located((By.XPATH, "//th[normalize-space()='amount']")))
            shot("5-table-sample-rows")
            steps.append("sample rows shown")
        except Exception as e:  # not fatal
            steps.append(f"sample rows tab: {type(e).__name__}")
        nav("SQL" if old else "Queries").click()
        ed = w.until(EC.element_to_be_clickable((By.CSS_SELECTOR, "[aria-label='SQL query']")))
        ed.click()
        ed.send_keys(
            "select kind, count(*) as n, round(sum(value), 2) as total from data.events group by kind order by kind"
        )
        ed.send_keys(Keys.CONTROL, Keys.ENTER)
        w.until(EC.visibility_of_element_located((By.XPATH, "//td[normalize-space()='buy']")))
        steps.append("SQL: group-by over the Parquet table returned rows")
        shot("6-sql-result")
        nav("Home").click()
        time.sleep(1)
        shot("7-home-with-tables")
        record(
            "UI in the system webview (WebKitGTK): import CSV + Parquet, browse, query, every main screen",
            True,
            "; ".join(steps),
            screenshots=shots,
        )
    except Exception as e:
        if d:
            try:
                shot("ui-failure")
            except Exception:
                pass
        record(
            "UI in the system webview (WebKitGTK): import CSV + Parquet, browse, query, every main screen",
            False,
            "; ".join(steps) + f"; FAILED: {type(e).__name__}: {str(e)[:500]}",
            screenshots=shots,
        )
    finally:
        if d:
            try:
                d.quit()
            except Exception:
                pass
        drv.terminate()
        drv.wait(timeout=10)
        time.sleep(2)
        kill_all()
    # the same data from the MCP side
    c = table_counts(home)
    record(
        "data imported in the UI is there (read through MCP)", c == {"orders": "1000", "events": "5000"}, json.dumps(c)
    )


def check_restart_webdriver():
    """Linux only (WebDriver): the engine dies while the app is open; the window shows the plain error page with the
    engine's output behind Details; "Restart engine" brings the UI back with a new engine, on the same catalog."""
    from selenium import webdriver
    from selenium.webdriver.common.by import By
    from selenium.webdriver.common.options import ArgOptions
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.webdriver.support.ui import WebDriverWait

    name = "engine dies while the app is open: plain error page, Details, Restart engine"
    home = fresh_home("restart")
    env = dict(os.environ, RESINK_CATALOG_HOME=str(home))
    drv = subprocess.Popen(
        [ARGS.tauri_driver, "--port", "4444"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=open(Path(ARGS.scratch) / "tauri-driver-restart.log", "w"),
    )
    time.sleep(1.5)
    opts = ArgOptions()
    opts.set_capability("browserName", "wry")
    opts.set_capability("tauri:options", {"application": ARGS.app_cmd[0]})
    d = None
    steps = []
    try:
        t0 = time.time() * 1000
        d = webdriver.Remote(command_executor="http://127.0.0.1:4444", options=opts)
        loaded = wait_log(t0, r"ui page loaded", 90)
        sp = log_since(t0, r"engine spawned pid (\d+)")
        assert loaded and sp, "the UI did not load"
        pid = int(re.search(r"pid (\d+)", sp[1]).group(1))
        t1 = time.time() * 1000
        os.kill(pid, signal.SIGKILL)
        assert wait_log(t1, r"error shown", 15), "no error shown"

        def on_start_page():
            for h in d.window_handles:
                d.switch_to.window(h)
                if not d.current_url.startswith("http://127.0.0.1:"):
                    els = d.find_elements(By.ID, "restart")
                    if els and els[0].is_displayed():
                        return True
            return False

        WebDriverWait(d, 20, ignored_exceptions=(Exception,)).until(lambda _: on_start_page())
        msg = d.find_element(By.ID, "message").text
        steps.append(f"message {msg!r}")
        d.find_element(By.TAG_NAME, "summary").click()
        detail = d.find_element(By.ID, "detail").text
        steps.append(f"Details opened: {detail.splitlines()[0][:80]!r}")
        f = Path(ARGS.out) / "screens" / "engine-died-error-page.png"
        f.parent.mkdir(parents=True, exist_ok=True)
        d.save_screenshot(str(f))
        t2 = time.time() * 1000
        d.find_element(By.ID, "restart").click()
        again = wait_log(t2, r"ui page loaded", 60)
        sp2 = log_since(t2, r"engine spawned pid (\d+)")
        steps.append(f"after Restart engine: new engine {sp2 and sp2[1]!r}, UI loaded {bool(again)}")
        WebDriverWait(d, 30, ignored_exceptions=(Exception,)).until(
            lambda _: any(
                d.switch_to.window(h) or d.current_url.startswith("http://127.0.0.1:") for h in d.window_handles
            )
        )
        w = WebDriverWait(d, 30)
        w.until(EC.visibility_of_element_located((By.XPATH, UI_READY)))
        steps.append("Home visible again")
        ok = (
            "stopped unexpectedly" in msg
            and "last finished version" in msg
            and "exited" in detail
            and bool(again)
            and bool(sp2)
            and int(re.search(r"pid (\d+)", sp2[1]).group(1)) != pid
        )
        record(name, ok, "; ".join(steps), screenshot=str(f))
    except Exception as e:
        record(name, False, "; ".join(steps) + f"; FAILED: {type(e).__name__}: {str(e)[:400]}")
    finally:
        if d:
            try:
                d.quit()
            except Exception:
                pass
        drv.terminate()
        drv.wait(timeout=10)
        time.sleep(2)
        kill_all()


def check_outside_webdriver():
    """Linux only (WebDriver): everything that leaves the app. Outside http(s) links, target=_blank links and the
    cloud sign-in open in the system browser (here a stand-in that writes down each URL), never in our window and
    never in a second webview; other schemes (file:) are refused; Download CSV saves to ~/Downloads; the page can
    write to the clipboard."""
    from selenium import webdriver
    from selenium.webdriver.common.by import By
    from selenium.webdriver.common.options import ArgOptions
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.webdriver.support.ui import WebDriverWait

    home = fresh_home("outside")
    opened = Path(ARGS.scratch) / "browser-opened.txt"
    opened.unlink(missing_ok=True)
    fake = Path(ARGS.scratch) / "fake-browser.sh"
    fake.write_text(f'#!/bin/sh\nprintf "%s\\n" "$1" >> "{opened}"\n')
    fake.chmod(0o755)
    downloads = Path.home() / "Downloads"
    shutil.rmtree(downloads, ignore_errors=True)
    # WebKitGTK saves a download itself, into the XDG Downloads folder; a desktop login defines it (xdg-user-dirs),
    # a bare container does not, and then WebKit tries "/". Define it as a desktop session would.
    user_dirs = Path.home() / ".config" / "user-dirs.dirs"
    if IS_LINUX and "XDG_DOWNLOAD_DIR" not in (user_dirs.read_text() if user_dirs.exists() else ""):
        user_dirs.parent.mkdir(parents=True, exist_ok=True)
        with open(user_dirs, "a") as f:
            f.write('XDG_DOWNLOAD_DIR="$HOME/Downloads"\n')
    env = dict(os.environ, RESINK_CATALOG_HOME=str(home), BROWSER=str(fake))
    drv = subprocess.Popen(
        [ARGS.tauri_driver, "--port", "4444"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=open(Path(ARGS.scratch) / "tauri-driver-outside.log", "w"),
    )
    time.sleep(1.5)
    opts = ArgOptions()
    opts.set_capability("browserName", "wry")
    opts.set_capability("tauri:options", {"application": ARGS.app_cmd[0]})
    d = None

    def browser_got(part, timeout=10.0):
        end = time.time() + timeout
        while True:
            if opened.exists() and part in opened.read_text():
                return True
            if time.time() >= end:
                return False
            time.sleep(0.2)

    leaving = r"opened in the system browser|could not open|new window|navigation refused|download"

    def ui_window():
        for h in d.window_handles:
            d.switch_to.window(h)
            if d.current_url.startswith("http://127.0.0.1:"):
                return True
        return False

    def add_link(id_, href, target=None):
        d.execute_script(
            "const a = document.createElement('a'); a.id = arguments[0]; a.href = arguments[1];"
            "if (arguments[2]) a.target = arguments[2]; a.textContent = 'test link ' + arguments[0];"
            "a.style = 'position:fixed;top:4px;left:4px;z-index:99999;background:#ff0;padding:6px';"
            "document.body.appendChild(a);",
            id_,
            href,
            target,
        )
        return d.find_element(By.ID, id_)

    results = []

    def item(what, ok, evidence):
        results.append(ok)
        record(f"leaving the app: {what}", ok, evidence)

    try:
        t0 = time.time() * 1000
        d = webdriver.Remote(command_executor="http://127.0.0.1:4444", options=opts)
        WebDriverWait(d, 90, ignored_exceptions=(Exception,)).until(lambda _: ui_window())
        w = WebDriverWait(d, 60)
        w.until(EC.visibility_of_element_located((By.XPATH, UI_READY)))
        pt = log_since(t0, r"engine listening on port (\d+)")
        port = int(re.search(r"port (\d+)", pt[1]).group(1))
        base = f"http://127.0.0.1:{port}"
        handles = len(d.window_handles)

        add_link("rc-out", "https://example.com/outside-link-test").click()
        time.sleep(1)
        item(
            "an outside https link opens in the system browser",
            browser_got("example.com/outside-link-test") and d.current_url.startswith(base),
            f"browser got it {browser_got('outside-link-test', 0)}; our window still on the engine "
            f"{d.current_url.startswith(base)}",
        )
        add_link("rc-blank", "http://example.org/new-tab-test", "_blank").click()
        time.sleep(1)
        item(
            "a target=_blank link opens in the system browser, no second window",
            browser_got("example.org/new-tab-test") and len(d.window_handles) == handles,
            f"browser got it {browser_got('new-tab-test', 0)}; windows {handles} -> {len(d.window_handles)}",
        )
        t1 = time.time() * 1000
        add_link("rc-file", "file:///etc/hostname").click()
        time.sleep(1)
        # WebKit itself already refuses an http page's file: link before asking the shell; either way it must
        # neither load in our window nor reach the system browser
        refused = log_since(t1, r"navigation refused: file:")
        item(
            "a file: link is refused (only http and https leave the app)",
            d.current_url.startswith(base) and "/etc/hostname" not in (opened.read_text() if opened.exists() else ""),
            f"window still on the engine {d.current_url.startswith(base)}; not in the browser; refused by "
            f"{'the shell (logged)' if refused else 'the webview before it reached the shell'}",
        )

        # the cloud sign-in for push: a table, its Push tab, Sign in
        tok = (home / "token").read_text().strip()
        data = str(Path(ARGS.fixtures) / "data")
        api(port, tok, "/api/v1/roots", {"path": data})
        api(port, tok, "/api/v1/sources/import", {"root": data})
        try:  # the cloud is off until an invitation is added (an engine from before has no invitation to add)
            api(port, tok, "/api/v1/cloud/invitation", {"url": "https://cloud.test"})
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
        t3 = time.time() * 1000
        # before the new look Sign in opens the page itself and offers it again; in the new look it offers the link
        old = old_look(d)
        d.get(f"{base}/tables/data.orders" if old else f"{base}/data/data.orders")
        w.until(
            EC.element_to_be_clickable(
                (By.XPATH, "//button[@role='tab'][normalize-space()='Push' or normalize-space()='Cloud']")
            )
        ).click()
        # the Cloud tab offers Sign in, or (from the send page on) a link to Settings, where Sign in is
        w.until(
            EC.element_to_be_clickable(
                (By.XPATH, "//button[normalize-space()='Sign in'] | //a[normalize-space()='Sign in under Settings']")
            )
        ).click()
        if "/settings" in d.current_url:
            w.until(EC.element_to_be_clickable((By.XPATH, "//button[normalize-space()='Sign in']"))).click()
        got = browser_got("/v1/device/authorize", 15) if old else None
        again = "Open the sign-in page again" if old else "Open the sign-in page"
        w.until(EC.element_to_be_clickable((By.XPATH, f"//a[normalize-space()='{again}']"))).click()
        time.sleep(1)
        n = opened.read_text().count("/v1/device/authorize") if opened.exists() else 0
        item(
            f"Sign in (push) and '{again}' open the sign-in page in the system browser",
            (got or not old)
            and n >= (2 if old else 1)
            and len(d.window_handles) == handles
            and d.current_url.startswith(base),
            f"after Sign in the browser got it {got}; sign-in pages opened in the browser: {n}; windows "
            f"{len(d.window_handles)}; our window still on the engine {d.current_url.startswith(base)}; "
            f"log {logs_since(t3, leaving)}",
        )

        # Download CSV from the SQL screen
        t2 = time.time() * 1000
        d.get(f"{base}/sql?table=data.orders" if old else f"{base}/queries?table=data.orders")
        w.until(EC.element_to_be_clickable((By.XPATH, "//button[normalize-space()='Download CSV']"))).click()
        hit = wait_log(t2, r"download finished: .*", 30)
        time.sleep(1)
        w.until(EC.element_to_be_clickable((By.XPATH, "//button[normalize-space()='Download CSV']"))).click()
        end = time.time() + 30
        while len(logs_since(t2, r"download finished: ")) < 2 and time.time() < end:
            time.sleep(0.2)
        finished = logs_since(t2, r"download finished: ")
        again = finished[1] if len(finished) > 1 else None
        files = sorted(downloads.glob("*")) if downloads.exists() else []
        head = files[0].read_text(errors="replace").splitlines()[0] if files else ""
        item(
            "Download CSV saves the result to the Downloads folder, a second time beside the first",
            bool(hit) and "saved" in hit[1] and "order_id" in head and bool(again) and len(files) == 2,
            f"{hit and hit[1]!r}, then {again!r}; files {[f.name for f in files]}; "
            f"first line {head[:60]!r}; "
            f"log {logs_since(t2, leaving)}",
        )

        # the clipboard, from a click (a user gesture), as a Copy button would do it
        d.execute_script(
            "const b = document.createElement('button'); b.id = 'rc-copy'; b.textContent = 'copy test';"
            "b.style = 'position:fixed;top:40px;left:4px;z-index:99999';"
            "b.onclick = () => navigator.clipboard.writeText('rc-clipboard-test')"
            "  .then(() => b.dataset.r = 'ok', (e) => b.dataset.r = 'error: ' + e);"
            "document.body.appendChild(b);"
        )
        b = d.find_element(By.ID, "rc-copy")
        b.click()
        WebDriverWait(d, 10).until(lambda _: b.get_attribute("data-r"))
        r = b.get_attribute("data-r")
        clip = subprocess.run(["xclip", "-selection", "clipboard", "-o"], capture_output=True, text=True, timeout=10)
        item(
            "the page can copy to the clipboard",
            r == "ok" and clip.stdout == "rc-clipboard-test",
            f"writeText: {r}; the system clipboard has {clip.stdout[:40]!r}",
        )
    except Exception as e:
        record("leaving the app", False, f"FAILED: {type(e).__name__}: {str(e)[:400]}")
    finally:
        if d:
            try:
                d.quit()
            except Exception:
                pass
        drv.terminate()
        drv.wait(timeout=10)
        time.sleep(2)
        kill_all()


def check_ui_screens_plain():
    """macOS and Windows: no WebDriver for the system webview there (WKWebView has none; Edge WebView2 needs
    msedgedriver). Import through the engine's API while the app is open, then a screenshot of the window."""
    home = fresh_home("ui")
    app = App(home, "ui-plain")
    ready = app.wait_ready()
    if ready is None:
        record("UI loads in the system webview", False, "the app did not load the UI; see the shell log")
        app.kill()
        return
    res = import_via_api(app)
    time.sleep(2)
    f = screenshot("ui-window")
    rows = res["query"].get("rows")
    record(
        "UI loads in the system webview; import CSV + Parquet and a query through the app's engine",
        bool(rows),
        f"UI loaded after {ready:.2f}s; query rows {rows}; screenshot {f}",
        screenshot=f,
    )
    app.quit()


def check_mcp():
    home = fresh_home("mcp")
    app = App(home, "mcp-open")
    app.wait_ready()
    import_via_api(app)
    calls = [
        ("tools/list", {}),
        ("tools/call", {"name": "list_tables", "arguments": {}}),
        ("tools/call", {"name": "query_sql", "arguments": {"sql": "select count(*) as n from data.orders"}}),
        ("tools/call", {"name": "query_sql", "arguments": {"sql": "drop table data.orders"}}),
    ]
    try:
        r = mcp_session(home, calls)
        tools = [t["name"] for t in r["responses"][0]["result"]["tools"]]
        ok = "query_sql" in tools and "1000" in mcp_text(r["responses"][2]) and "orders" in mcp_text(r["responses"][1])
        refused = "read-only" in mcp_text(r["responses"][3]).lower() or r["responses"][3].get("result", {}).get(
            "isError"
        )
        record(
            "MCP from the packaged engine while the app is open",
            ok and bool(refused),
            f"server {r['server']}, started in {r['init_s']}s, {len(tools)} tools; count -> "
            f"{mcp_text(r['responses'][2])[:80]!r}; a DROP was refused: {bool(refused)}",
        )
    except Exception as e:
        record("MCP from the packaged engine while the app is open", False, f"{type(e).__name__}: {e}")
    app.quit()
    try:
        r = mcp_session(home, calls[1:3])
        record(
            "MCP from the packaged engine while the app is closed",
            "1000" in mcp_text(r["responses"][1]),
            f"started in {r['init_s']}s; {mcp_text(r['responses'][1])[:80]!r}",
        )
    except Exception as e:
        record("MCP from the packaged engine while the app is closed", False, f"{type(e).__name__}: {e}")


def after_stop(label: str, home: Path, engine_pid: int | None, grace: float = 10):
    gone = wait_gone(engine_pid, grace) if engine_pid else None
    # the webview's own processes notice a killed host by themselves; WebView2 can take a few seconds for it
    t0 = time.time()
    time.sleep(0.5)
    left = ours_left()
    while left and time.time() - t0 < grace:
        time.sleep(0.5)
        left = ours_left()
    webview_s = round(time.time() - t0, 1)
    free = lock_free(home)
    try:
        intact = sqlite_ok(home)
        c = table_counts(home)
        intact = intact and c == {"orders": "1000", "events": "5000"}
    except Exception as e:
        intact, c = False, {"error": str(e)}
    ok = gone is not None and not left and free and intact
    record(
        label,
        ok,
        f"engine gone {f'after {gone:.1f}s' if gone is not None else 'NO'}; "
        f"processes left {[(p['pid'], p['cmd'][:60]) for p in left]} (looked for {webview_s}s); "
        f"lock released {free}; catalog.db integrity ok and rows {c}",
    )
    if left:
        kill_all()


def check_lifecycle():
    home = fresh_home("life")
    app = App(home, "life-seed")
    app.wait_ready()
    import_via_api(app)
    pid = app.engine_pid
    quit_ok = app.quit()
    after_stop(f"clean quit ({app.quit_method}{'' if quit_ok else ', DID NOT exit'})", home, pid)

    app = App(home, "life-sigkill")
    app.wait_ready()
    pid = app.engine_pid
    app.kill()
    after_stop("shell killed (SIGKILL / taskkill /F): engine follows", home, pid)

    app = App(home, "life-engine-killed")
    app.wait_ready()
    pid = app.engine_pid
    t = time.time() * 1000
    if IS_WIN:
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
    else:
        os.kill(pid, signal.SIGKILL)
    hit = wait_log(t, r"error shown", 10)
    time.sleep(1)
    f = screenshot("engine-killed-error")
    record(
        "engine killed: the window says so",
        bool(hit),
        (hit[1] if hit else "no error shown") + f"; screenshot {f}",
        screenshot=f,
    )
    app.quit()
    after_stop("engine killed: after quitting the shell", home, pid)


def check_start_error():
    bad = Path(ARGS.scratch) / "home-is-a-file"
    bad.write_text("not a directory")
    t = time.time() * 1000
    app = App(bad, "start-error")
    hit = wait_log(t, r"error shown", 60)
    time.sleep(1.5)
    f = screenshot("start-error")
    record(
        "engine fails to start: readable error",
        bool(hit),
        (hit[1] if hit else "no error shown") + f"; screenshot {f}",
        screenshot=f,
    )
    app.quit()
    if app.p.poll() is None:
        app.kill()


def check_one_window():
    """Exactly one window after the UI has loaded, after a normal start and after a slow one (the start window is
    created 4 s late, as the first WebView2 start on Windows does, while the engine is ready after about 1.5 s)."""
    for label, delay in (("normal start", None), ("slow window start", "4000")):
        home = fresh_home("one-window")
        env_extra = {"RESINK_DESKTOP_TEST_WINDOW_DELAY_MS": delay} if delay else {}
        app = App(home, f"one-window-{'slow' if delay else 'normal'}", env_extra)
        ready = app.wait_ready()
        hit = wait_log(app.t_ms, r"windows open: \d+", 20)
        n = int(re.search(r"windows open: (\d+)", hit[1]).group(1)) if hit else None
        wm = ""
        if IS_LINUX:
            r = subprocess.run(["wmctrl", "-l"], capture_output=True, text=True)
            wm = f"; window manager lists {sum('Resink Catalog' in x for x in r.stdout.splitlines())}"
        record(
            f"exactly one window after a {label}",
            ready is not None and n == 1,
            f"UI loaded after {ready}s; {hit[1] if hit else 'no window count logged'}{wm}",
        )
        app.quit()
        if app.p.poll() is None:
            app.kill()


def write_big_csv(path: Path, rows: int, version: int) -> None:
    """A CSV big enough that importing it takes a few seconds, so the engine can be killed in the middle."""
    with open(path, "w", newline="") as f:
        f.write("id,customer,amount,day\n")
        for i in range(rows):
            f.write(f"{i},c{(i * 7 + version) % 997:03d},{(i % 5000) * 0.25 + version:.2f},2026-11-{1 + i % 28:02d}\n")


def check_kill_during_import():
    """The engine dies in the middle of an import (killed), and is started again: with "Restart engine" on Linux
    (WebDriver), by opening the app again elsewhere. The table must then be either the old or the new version, the
    catalog intact, and the same file must import again."""
    name = "engine killed during an import: the table is the old or the new version; the file imports again"
    home = fresh_home("kill-import")
    data = Path(ARGS.scratch) / "kill-import-data"
    shutil.rmtree(data, ignore_errors=True)
    data.mkdir(parents=True)
    big = data / "big.csv"
    n_old, n_new = 1_500_000, 1_800_000
    write_big_csv(big, n_old, 1)
    use_button = IS_LINUX and bool(ARGS.tauri_driver)
    d = drv = app = None
    steps = []
    try:
        if use_button:
            from selenium import webdriver
            from selenium.webdriver.common.by import By
            from selenium.webdriver.common.options import ArgOptions
            from selenium.webdriver.support.ui import WebDriverWait

            env = dict(os.environ, RESINK_CATALOG_HOME=str(home))
            drv = subprocess.Popen(
                [ARGS.tauri_driver, "--port", "4444"],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=open(Path(ARGS.scratch) / "tauri-driver-kill-import.log", "w"),
            )
            time.sleep(1.5)
            opts = ArgOptions()
            opts.set_capability("browserName", "wry")
            opts.set_capability("tauri:options", {"application": ARGS.app_cmd[0]})
            t0 = time.time() * 1000
            d = webdriver.Remote(command_executor="http://127.0.0.1:4444", options=opts)
        else:
            app = App(home, "kill-import")
            t0 = app.t_ms

        def engine_now(since):
            assert wait_log(since, r"ui page loaded", 90), "the UI did not load"
            sp = log_since(since, r"engine spawned pid (\d+)")
            pt = log_since(since, r"engine listening on port (\d+)")
            return int(re.search(r"pid (\d+)", sp[1]).group(1)), int(re.search(r"port (\d+)", pt[1]).group(1))

        pid, port = engine_now(t0)
        tok = (home / "token").read_text().strip()
        t = time.time()
        res = api(port, tok, "/api/v1/sources/import", {"file": str(big)}, timeout=300)
        took = time.time() - t
        table = res[0].get("table") or res[0].get("target_table")
        count = lambda p: api(p, tok, "/api/v1/query", {"sql": f"select count(*) as n from {table}"})["rows"][0][0]  # noqa: E731
        steps.append(f"first import of {n_old} rows into {table} took {took:.1f}s")
        assert count(port) == n_old

        before, target, killed_during = n_old, None, False
        import threading

        for k, frac in enumerate((0.5, 0.3, 0.15)):
            target = n_new + k
            write_big_csv(big, target, 2 + k)  # the file changes: the next import replaces the table
            result: dict = {}

            def run(result=result):
                try:
                    result["r"] = api(port, tok, "/api/v1/sources/import", {"file": str(big)}, timeout=300)
                except Exception as e:  # the connection drops when the engine dies
                    result["e"] = type(e).__name__

            th = threading.Thread(target=run)
            t_kill = time.time() * 1000
            th.start()
            time.sleep(took * frac)
            if th.is_alive():
                if IS_WIN:
                    subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
                else:
                    os.kill(pid, signal.SIGKILL)
                th.join(30)
                killed_during = "e" in result
                steps.append(f"engine killed {took * frac:.1f}s into the import of {target} rows ({result.get('e')})")
                break
            th.join()
            before = target
            steps.append(f"the import finished within {took * frac:.1f}s; trying earlier")
        assert killed_during, "could not kill the engine during the import"
        assert wait_log(t_kill, r"error shown", 15), "no error shown"
        t_restart = time.time() * 1000
        if use_button:

            def on_start_page():
                for h in d.window_handles:
                    d.switch_to.window(h)
                    if not d.current_url.startswith("http://127.0.0.1:"):
                        els = d.find_elements(By.ID, "restart")
                        if els and els[0].is_displayed():
                            return True
                return False

            WebDriverWait(d, 20, ignored_exceptions=(Exception,)).until(lambda _: on_start_page())
            steps.append(f"message {d.find_element(By.ID, 'message').text!r}")
            d.find_element(By.ID, "restart").click()
            steps.append("Restart engine clicked")
        else:
            app.quit()
            app = App(home, "kill-import-again")
            t_restart = app.t_ms
            steps.append("app opened again (no WebDriver here to click Restart engine)")
        pid, port = engine_now(t_restart)
        rows_after = count(port)
        srcs = api(port, tok, "/api/v1/sources")
        st = [x.get("status") for x in srcs if str(x.get("path", "")).endswith("big.csv")]
        steps.append(f"after the restart: {rows_after} rows, source status {st}")
        cleaned = ""
        elog = log_dir() / "engine.log"
        if elog.exists():
            m = re.findall(r"removed (\d+) leftover file", elog.read_text(errors="replace"))
            cleaned = f"; startup cleanup removed {m[-1]} leftover file(s)" if m else "; no leftover files reported"
        res2 = api(port, tok, "/api/v1/sources/import", {"file": str(big)}, timeout=300)
        rows_final = count(port)
        steps.append(f"imported again: {res2[0].get('outcome')}, {rows_final} rows{cleaned}")
        ok = rows_after in (before, target) and rows_final == target and sqlite_ok(home)
        record(name, ok, "; ".join(steps))
    except Exception as e:
        record(name, False, "; ".join(steps) + f"; FAILED: {type(e).__name__}: {str(e)[:400]}")
    finally:
        if d:
            try:
                d.quit()
            except Exception:
                pass
        if drv:
            drv.terminate()
            drv.wait(timeout=10)
        if app is not None and app.p.poll() is None:
            app.quit()
        time.sleep(1)
        kill_all()


def check_cli_and_app():
    """The command line and the app on one catalog at the same time. Reading and importing work side by side; the two
    commands that need the catalog to themselves (restore, cleanup) refuse with a plain message that names the app."""
    home = fresh_home("cli-and-app")
    app = App(home, "cli-and-app")
    if app.wait_ready() is None:
        record("command line while the app is open", False, "the app did not start")
        app.quit()
        return
    env = dict(os.environ, RESINK_CATALOG_HOME=str(home))

    def cli(*args, timeout=120):
        return subprocess.run(ARGS.engine_cmd + list(args), capture_output=True, text=True, env=env, timeout=timeout)

    def item(what, ok, evidence):
        record(f"command line while the app is open: {what}", ok, evidence)

    csv = Path(ARGS.scratch) / "cli-rows.csv"
    csv.write_text("id,name\n" + "".join(f"{i},row {i}\n" for i in range(250)))
    r = cli("import", str(csv), "--table", "data.cli_rows")
    seen = None
    if r.returncode == 0:
        try:
            q = api(app.port, app.token(), "/api/v1/query", {"sql": "select count(*) as n from data.cli_rows"})
            seen = re.findall(r"\d+", json.dumps(q.get("rows", q)))
        except Exception as e:
            seen = [f"{type(e).__name__}: {e}"]
    item(
        "an import from the command line shows in the app",
        r.returncode == 0 and bool(seen) and "250" in seen,
        f"exit {r.returncode}; the app counts {seen}; {(r.stderr or r.stdout).strip()[-160:]!r}",
    )

    t = time.time()
    p = subprocess.Popen(
        ARGS.engine_cmd + ["serve", "--port", "0", "--no-browser"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    m = re.search(r"127\.0\.0\.1:(\d+)/", p.stdout.readline())
    up = False
    while m and time.time() - t < 60:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{m.group(1)}/healthz", timeout=1)
            up = True
            break
        except Exception:
            time.sleep(0.05)
    p.terminate()
    try:
        p.wait(timeout=10)
    except subprocess.TimeoutExpired:
        p.kill()
    item("a second `serve` starts beside the app", up, f"healthy after {round(time.time() - t, 2)}s" if up else "no")

    dest = Path(ARGS.scratch) / "cli-and-app-backup"
    shutil.rmtree(dest, ignore_errors=True)
    r = cli("backup", str(dest))
    item("backup works", r.returncode == 0, (r.stdout or r.stderr).strip()[-160:])

    for what, args in (("restore", ["restore", str(dest), "--replace"]), ("cleanup", ["cleanup"])):
        r = cli(*args)
        msg = r.stderr.strip()
        plain = "Resink Catalog app" in msg and "Traceback" not in msg and "quit the app" in msg
        item(f"{what} is refused with a message that names the app", r.returncode != 0 and plain, f"{msg[-300:]!r}")
    rows_ok = False
    try:
        q = api(app.port, app.token(), "/api/v1/query", {"sql": "select count(*) as n from data.cli_rows"})
        rows_ok = "250" in re.findall(r"\d+", json.dumps(q.get("rows", q)))
    except Exception:
        pass
    app.quit()
    r = cli("cleanup")
    item(
        "after the app is closed, cleanup runs and the table is still there",
        r.returncode == 0 and rows_ok,
        f"app still had 250 rows after the refusals: {rows_ok}; cleanup exit {r.returncode}: "
        f"{(r.stdout or r.stderr).strip()[-120:]!r}",
    )
    shutil.rmtree(dest, ignore_errors=True)


def check_pick_and_drop():
    """The one shell function the engine's page gets (window.resinkDesktop.pickPath) and dropped paths, on all three
    systems without WebDriver: the shell's test hooks inject the dialog's answers and a drop, and a probe script
    writes what every call returned into the page title, which the shell logs. A second local origin, let into the
    window by a test hook, must get nothing."""
    import http.server
    import threading

    site = Path(ARGS.scratch) / "foreign-site"
    site.mkdir(parents=True, exist_ok=True)
    (site / "index.html").write_text("<!doctype html><title>foreign</title><p>another local page</p>")

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **k):
            super().__init__(*a, directory=str(site), **k)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    foreign = srv.server_address[1]
    folder = str(Path(ARGS.fixtures) / "data")
    odd = Path(ARGS.scratch) / "a folder with 'quotes' & spaces"  # a name valid on all three systems
    odd.mkdir(parents=True, exist_ok=True)
    dropped = [str(Path(ARGS.fixtures) / "data" / "orders.csv"), str(odd)]
    home = fresh_home("pick")
    app = App(
        home,
        "pick",
        env_extra={
            "RESINK_DESKTOP_TEST_PROBE": "1",
            "RESINK_DESKTOP_TEST_FOREIGN_PORT": str(foreign),
            "RESINK_DESKTOP_TEST_PICK_FOLDER": folder,
            "RESINK_DESKTOP_TEST_PICK_FILE": "cancel",
            "RESINK_DESKTOP_TEST_DROP": json.dumps(dropped),
        },
    )

    def item(what, ok, evidence):
        record(f"choose files and folders: {what}", ok, evidence)

    try:
        if app.wait_ready() is None:
            item("the app starts", False, "no UI")
            return
        engine = f"http://127.0.0.1:{app.port}"
        probes: dict = {}
        drop = None
        end = time.time() + 40
        while time.time() < end and (len(probes) < 2 or drop is None):
            for line in logs_since(app.t_ms, r"page title: rc-"):
                body = line.split("page title: ", 1)[1]
                if body.startswith("rc-probe:"):
                    r = json.loads(body[len("rc-probe:") :])
                    probes[r.get("origin")] = r
                elif body.startswith("rc-dropped:"):
                    drop = json.loads(body[len("rc-dropped:") :])
            time.sleep(0.3)
        mine = probes.get(engine, {})
        other = probes.get(f"http://127.0.0.1:{foreign}", {})
        denied = lambda r: isinstance(r, dict) and "err" in r  # noqa: E731
        item(
            "the engine's page picks a folder (the injected answer) and gets null for a cancelled file",
            mine.get("api") == "object"
            and mine.get("folder") == {"ok": folder}
            and mine.get("file") == {"ok": None}
            and denied(mine.get("other")),
            f"api {mine.get('api')}; folder {mine.get('folder')}; file {mine.get('file')}; other kind "
            f"{mine.get('other')}",
        )
        item(
            "the engine's page gets nothing else from the shell (restart, dialog and file plugins refused)",
            bool(mine) and all(denied(mine.get(k)) for k in ("restart", "dialog", "fs")),
            f"restart {mine.get('restart')}; dialog {mine.get('dialog')}; fs {mine.get('fs')}",
        )
        item(
            "another local page in the same window gets nothing: no resinkDesktop, every command refused",
            bool(other)
            and other.get("api") == "undefined"
            and all(denied(other.get(k)) for k in ("direct", "restart", "dialog", "fs")),
            f"{json.dumps(other)[:400] if other else 'the other page never reported'}",
        )
        item(
            "dropped paths reach the engine's page as resink:paths-dropped",
            drop == dropped,
            f"got {drop!r}; {logs_since(app.t_ms, r'paths dropped|drop ignored')}",
        )
    finally:
        app.quit()
        srv.shutdown()


OCTOBER_TOTAL = (
    'SELECT sum("Total") - sum("Refunded Amount") FROM shopify.orders_export '
    """WHERE "Financial Status" IS NOT NULL AND substr(CAST("Created at" AS VARCHAR), 1, 7) = '2026-10'"""
)
# the shop's Excel stage (acceptance/shop/excel.py), when the engine reads Excel: one month's workbook dropped on
# its own, and a dropped folder of a workbook per month (one data set)
ORDERS_TOTAL = 'SELECT count(*), sum("Total") FROM {table}'


def owner_choice(path: str, q: dict) -> str | None:
    """What the shop's owner answers (acceptance/run.py, owner_answer): the truth of the fictional shop's files."""
    p = Path(path).as_posix()
    if q.get("kind") == "columns" and "/bank_statement_" in p and q.get("pairs") == [["Payee", "Counterparty"]]:
        return "rename"  # the bank renamed Payee to Counterparty in November
    if q.get("kind") == "date_order" and "/bank_statement_" in p:
        return "day_first"  # a European bank
    if q.get("kind") == "total_row":
        return "drop" if "/sales_over_time_" in p else "keep"
    if q.get("kind") == "sheet_errors" and p.lower().endswith((".xlsx", ".xlsm")):
        return "empty"  # the broken reference (#REF!) holds no value the owner knows
    return None


def money(app, sql: str) -> str | None:
    """The first value of a query, as money (two decimals), or None."""
    r = api(app.port, app.token(), "/api/v1/query", {"sql": sql})
    v = r["rows"][0][-1] if r.get("rows") else None
    return None if v is None else f"{float(v):.2f}"


def october(app) -> str | None:
    return money(app, OCTOBER_TOTAL)


def answer_waiting(app, asked: list[str]) -> None:
    """Answer each waiting file the way the owner would (the truth), else with the recommended choice."""
    for _ in range(10):
        waiting = api(app.port, app.token(), "/api/v1/questions")
        if not waiting:
            return
        for src in waiting:
            q = src.get("question") or {}
            choice = owner_choice(src["path"], q) or q.get("recommended")
            asked.append(f"{Path(src['path']).name}: {q.get('kind')} -> {choice}")
            api(app.port, app.token(), f"/api/v1/sources/{src['id']}/answer", {"choice": choice}, timeout=300)


def sources_under(app, place: Path) -> list[dict]:
    """The sources of a file, or of the files of a folder."""
    out = []
    for s in api(app.port, app.token(), "/api/v1/sources"):
        p = Path(s["path"])
        if p == place or p.parent == place:
            out.append(s)
    return out


def check_owner_path():
    """The path the owner cares about, with the fictional shop of the acceptance tests and its answer key: install,
    choose the shop folder (the system window's answer injected), import, answer the waiting questions, read the
    October total; the next month's files arrive (the corrected October export, November); quit, upgrade, the
    same total. With the Excel stage, one month's workbook and a folder of monthly workbooks are dropped on the window
    first (a real drop, handled by the page). The page's part goes through the engine's API, as the screens do."""
    shop = Path(ARGS.fixtures) / "shop"
    if not (shop / "answer_key.json").exists():
        record("the owner's path", False, f"no shop fixture in {shop}")
        return
    key = json.loads((shop / "answer_key.json").read_text(encoding="utf-8"))
    first = key["files"]["stage1/shopify/orders_export_2026-10.csv"]["kept_by_created_month"]["2026-10"]
    truth = key["monthly"]["2026-10"]["order_month_kept"]
    folder = Path(ARGS.scratch) / "Fernhill Tea Co"
    shutil.rmtree(folder, ignore_errors=True)
    shutil.copytree(shop / "stage1" / "exports", folder)
    env = {
        "RESINK_DESKTOP_TEST_PROBE": "1",
        "RESINK_DESKTOP_TEST_PICK_FOLDER": str(folder),
        "RESINK_DESKTOP_TEST_PICK_FILE": "cancel",
    }
    excel = shop / "excel"
    workbook = monthly = None
    if (excel / "orders_2026-10.xlsx").exists() and (excel / "monthly").is_dir():
        workbook = Path(ARGS.scratch) / "Fernhill workbooks" / "orders_2026-10.xlsx"
        monthly = Path(ARGS.scratch) / "Fernhill monthly"
        for d in (workbook.parent, monthly):
            shutil.rmtree(d, ignore_errors=True)
        workbook.parent.mkdir(parents=True)
        shutil.copy2(excel / "orders_2026-10.xlsx", workbook)
        shutil.copytree(excel / "monthly", monthly)
        env["RESINK_DESKTOP_TEST_DROP"] = json.dumps([str(workbook), str(monthly)])
    home = fresh_home("owner")
    t0 = time.time()
    steps: list[str] = []
    asked: list[str] = []
    kept: dict[str, str | None] = {}  # what must be the same after the upgrade

    def item(what, ok, evidence):
        record(f"the owner's path: {what}", ok, evidence)

    app = App(home, "owner", env_extra=env)
    app2 = None
    try:
        if app.wait_ready() is None:
            item("the app starts", False, "no UI")
            return
        steps.append(f"version {app.version}, UI after {app.ready:.1f}s")
        picked = None
        end = time.time() + 30
        while picked is None and time.time() < end:
            for line in logs_since(app.t_ms, r"page title: rc-probe:"):
                r = json.loads(line.split("page title: rc-probe:", 1)[1])
                if r.get("origin") == f"http://127.0.0.1:{app.port}":
                    picked = (r.get("folder") or {}).get("ok")
            time.sleep(0.3)
        item(
            "the shop folder is chosen in the system's window (answer injected)",
            picked == str(folder),
            f"pickPath('folder') gave {picked!r}",
        )
        if picked != str(folder):
            return
        if workbook is not None:
            # the drop reaches the Welcome screen: a workbook is imported at once (or waits for an answer), a folder
            # is only looked at
            t = time.time()
            end = time.time() + 120
            got_file: list[dict] = []
            got_folder: list[dict] = []
            while time.time() < end:
                got_file = sources_under(app, workbook)
                got_folder = sources_under(app, monthly)
                if got_file and all(s["status"] in ("imported", "waiting") for s in got_file) and len(got_folder) == 3:
                    break
                time.sleep(0.5)
            answer_waiting(app, asked)
            got_file = sources_under(app, workbook)
            table = got_file[0]["target_table"] if got_file else None
            r = api(app.port, app.token(), "/api/v1/query", {"sql": ORDERS_TOTAL.format(table=table)}) if table else {}
            rows, total = (r.get("rows") or [[None, None]])[0]
            total = None if total is None else f"{float(total):.2f}"
            want = key["excel"]["orders_2026-10.xlsx"]
            kept["dropped workbook"] = total
            item(
                "one workbook dropped on the window is imported at once, with the right total",
                rows == want["rows"]
                and total == want["sum_Total"]
                and all(s["status"] == "imported" for s in got_file),
                f"{workbook.name}: {[(s.get('member'), s['status'], s['target_table']) for s in got_file]}; {rows} "
                f"orders, Total {total}; the answer key {want['rows']} orders, {want['sum_Total']}; questions {asked}; "
                f"{time.time() - t:.1f}s after the window was ready",
            )
            # the dropped folder: nothing imported until the person confirms, as for any folder
            proposed = [s["status"] for s in got_folder]
            t = time.time()
            api(app.port, app.token(), "/api/v1/sources/import", {"root": str(monthly)}, timeout=300)
            answer_waiting(app, asked)
            tables = sorted({s["target_table"] for s in sources_under(app, monthly)})
            r = (
                api(app.port, app.token(), "/api/v1/query", {"sql": ORDERS_TOTAL.format(table=tables[0])})
                if tables
                else {}
            )
            rows, total = (r.get("rows") or [[None, None]])[0]
            total = None if total is None else f"{float(total):.2f}"
            want = key["excel"]["monthly/orders_2026-*.xlsx"]
            kept["monthly total"] = total
            item(
                "a folder of a workbook per month, dropped and confirmed, is one data set with the right total",
                proposed == ["proposed"] * 3
                and len(tables) == 1
                and rows == want["rows"]
                and total == want["sum_Total"],
                f"before the import {proposed}; data sets {tables}; {rows} orders, Total {total}; the answer key "
                f"{want['rows']} orders, {want['sum_Total']}; {time.time() - t:.1f}s",
            )
        t = time.time()
        api(app.port, app.token(), "/api/v1/roots", {"path": picked})
        res = api(app.port, app.token(), "/api/v1/sources/import", {"root": picked}, timeout=300)
        answer_waiting(app, asked)
        kinds = sorted({x.get("outcome") for x in res})
        oct1 = october(app)
        steps.append(f"imported {len(res)} files ({', '.join(map(str, kinds))}) in {time.time() - t:.1f}s")
        item(
            "after the first import the October total is the files' own",
            oct1 == first,
            f"October total {oct1}, the answer key for these files {first}; " + "; ".join(steps),
        )
        # next month: the corrected October export replaces the old one, November arrives
        shutil.copytree(shop / "stage2" / "exports", folder, dirs_exist_ok=True)
        t = time.time()
        api(app.port, app.token(), "/api/v1/sources/scan", {"apply": True}, timeout=300)
        api(app.port, app.token(), "/api/v1/roots", {"path": picked})
        api(app.port, app.token(), "/api/v1/sources/import", {"root": picked}, timeout=300)
        answer_waiting(app, asked)
        left = api(app.port, app.token(), "/api/v1/questions")
        oct2 = october(app)
        kept["October"] = oct2
        item(
            "the next month's files and the waiting questions answered: October is true",
            oct2 == truth and bool(asked) and not left,
            f"October total {oct2}, the answer key {truth}; questions answered {asked}; still waiting {len(left)}; "
            f"{time.time() - t:.1f}s",
        )
        app.quit()
        if not ARGS.upgrade_to:
            return
        r = ARGS.install(ARGS.upgrade_to)
        app2 = App(home, "owner-upgraded")
        app2.wait_ready()
        after = {"October": october(app2) if app2.port else None}
        if workbook is not None and app2.port:
            tw = sources_under(app2, workbook)
            tm = sources_under(app2, monthly)
            after["dropped workbook"] = money(app2, ORDERS_TOTAL.format(table=tw[0]["target_table"])) if tw else None
            after["monthly total"] = money(app2, ORDERS_TOTAL.format(table=tm[0]["target_table"])) if tm else None
        item(
            "after quitting and upgrading, the same totals",
            r.returncode == 0 and app2.version not in (None, app.version) and after == kept,
            f"{app.version} -> {app2.version} (installer exit {r.returncode}); before {kept}, after {after}; "
            f"the whole path took {time.time() - t0:.0f}s",
        )
    except Exception as e:
        item("ran through", False, f"{type(e).__name__}: {str(e)[:300]}; " + "; ".join(steps))
    finally:
        for a in (app, app2):
            if a is not None and a.p.poll() is None:
                a.quit()
        kill_all()
        if ARGS.upgrade_to and ARGS.downgrade_to:  # the later checks expect version A installed
            ARGS.install(ARGS.downgrade_to)


def check_previous_version():
    """An upgrade from an earlier test build (--previous, such as the one the owner has) to this one keeps the data:
    the tables, the answers to the files' questions (nothing is asked again), the saved queries and the notes."""
    if not (ARGS.previous and ARGS.downgrade_to):
        return
    shop = Path(ARGS.fixtures) / "shop"
    folder = Path(ARGS.scratch) / "Fernhill Tea Co (previous)"
    shutil.rmtree(folder, ignore_errors=True)
    shutil.copytree(shop / "stage1" / "exports", folder)
    note = "Checked against the bank statement, 2 November"
    saved = "October total, orders"
    old = new = None
    try:
        r0 = ARGS.install(ARGS.previous)
        home = fresh_home("previous")
        old = App(home, "previous-old")
        old.wait_ready()
        asked: list[str] = []
        api(old.port, old.token(), "/api/v1/roots", {"path": str(folder)})
        api(old.port, old.token(), "/api/v1/sources/import", {"root": str(folder)}, timeout=300)
        answer_waiting(old, asked)
        # the next month: the bank renamed a column, a question the owner answers once
        shutil.copytree(shop / "stage2" / "exports", folder, dirs_exist_ok=True)
        api(old.port, old.token(), "/api/v1/sources/scan", {"apply": True}, timeout=300)
        api(old.port, old.token(), "/api/v1/sources/import", {"root": str(folder)}, timeout=300)
        answer_waiting(old, asked)
        api(old.port, old.token(), "/api/v1/queries", {"name": saved, "sql": OCTOBER_TOTAL})
        api(old.port, old.token(), "/api/v1/tables/shopify.orders_export/notes", {"body": note})

        def state(app) -> dict:
            tables = api(app.port, app.token(), "/api/v1/tables")
            tables = tables.get("tables", tables) if isinstance(tables, dict) else tables
            names = sorted(t["name"] if isinstance(t, dict) else str(t) for t in tables)
            info = json.dumps(api(app.port, app.token(), "/api/v1/tables/shopify.orders_export"))
            queries = [q.get("name") for q in api(app.port, app.token(), "/api/v1/queries")]
            srcs = api(app.port, app.token(), "/api/v1/sources")
            return {
                "tables": names,
                "October": october(app),
                "saved query": saved in queries,
                "note": note in info,
                "imported files": sorted(Path(s["path"]).name for s in srcs if s["status"] == "imported"),
            }

        before = state(old)
        v_old = old.version
        old.quit()
        r1 = ARGS.install(ARGS.downgrade_to)  # this build's first version
        new = App(home, "previous-new")
        new.wait_ready()
        after = state(new)
        # the answers stay: looking at the folder again and importing it asks nothing
        api(new.port, new.token(), "/api/v1/sources/scan", {"apply": True}, timeout=300)
        api(new.port, new.token(), "/api/v1/sources/import", {"root": str(folder)}, timeout=300)
        again = api(new.port, new.token(), "/api/v1/questions")
        record(
            "upgrade from the previous test build keeps the tables, the answers, the saved queries and the notes",
            r0.returncode == 0
            and r1.returncode == 0
            and new.version not in (None, v_old)
            and bool(asked)
            and before["saved query"]
            and before["note"]
            and after == before
            and not again,
            f"{v_old} -> {new.version} (installer exits {r0.returncode}, {r1.returncode}); answered before {asked}; "
            f"before {before}; after {after}; asked again after a new import {len(again)}",
        )
    except Exception as e:
        record("upgrade from the previous test build", False, f"{type(e).__name__}: {str(e)[:300]}")
    finally:
        for a in (old, new):
            if a is not None and a.p.poll() is None:
                a.quit()
        kill_all()
        ARGS.install(ARGS.downgrade_to)  # the later checks expect version A installed


def check_single_instance():
    home = fresh_home("single")
    app = App(home, "single-1")
    app.wait_ready()
    t = time.time() * 1000
    env = dict(os.environ, RESINK_CATALOG_HOME=str(home))
    t0 = time.time()
    second = subprocess.run(ARGS.app_cmd, env=env, capture_output=True, timeout=60)
    took = time.time() - t0
    hit = wait_log(t, r"second instance started", 5)
    engines = [p for p in processes() if "engine" in p["cmd"]]
    active = ""
    if IS_LINUX:
        active = subprocess.run(
            ["xdotool", "getactivewindow", "getwindowname"], capture_output=True, text=True
        ).stdout.strip()
    record(
        "second launch focuses the first window",
        bool(hit) and second.returncode == 0 and len(engines) == 1,
        f"second process exited {second.returncode} after {took:.2f}s; first logged {hit[1] if hit else 'nothing'!r}; "
        f"engines running {len(engines)}; active window {active!r}",
    )
    app.quit()


def check_token_not_logged():
    tokens = {h.read_text().strip() for h in Path(ARGS.scratch).glob("home-*/token")}
    places = [
        log_dir(),
        Path(ARGS.scratch) / "shell-logs",
        Path(ARGS.scratch) / "tauri-driver.log",
    ] + webview_data_dirs()
    hits = []
    for base in places:
        files = [base] if base.is_file() else (list(base.rglob("*")) if base.exists() else [])
        for f in files:
            if f.is_file():
                try:
                    data = f.read_bytes()
                except OSError:
                    continue
                for tok in tokens:
                    if tok.encode() in data:
                        hits.append(str(f))
    record(
        "token not written to logs or webview storage",
        not hits,
        f"searched {len(tokens)} tokens in shell logs, engine logs, driver log and webview data: "
        + (f"FOUND in {sorted(set(hits))}" if hits else "not found"),
    )


A_NAMES = ["Åsa Lindqvist", "Zoë Marchetti", "Ignacio Fernández"]  # the A files' customers (make_fixtures.py)
A_TOTAL = "select count(*), sum(amount) from a.orders"


def a_totals(app: App, as_of: dict | None = None) -> list:
    body = {"sql": A_TOTAL, **({"as_of": as_of} if as_of else {})}
    r = api(app.port, app.token(), "/api/v1/query", body)["rows"][0]
    return [int(r[0]), None if r[1] is None else f"{float(r[1]):.2f}"]


def import_a(app: App, folder: Path) -> None:
    api(app.port, app.token(), "/api/v1/roots", {"path": str(folder)})
    api(app.port, app.token(), "/api/v1/sources/import", {"root": str(folder)}, timeout=300)


def check_backup_elsewhere():
    """Back up in the installed app, restore into a second place (another folder, its name with a space, as on
    another computer): the A and B totals are the same, now and in the earlier version (ticket E07)."""
    folder = Path(ARGS.scratch) / "A files" / "a"  # the folder's name is the namespace: a.orders
    shutil.rmtree(folder.parent, ignore_errors=True)
    shutil.copytree(Path(ARGS.fixtures) / "a", folder)
    home_a = fresh_home("backup-a")
    home_b = Path(ARGS.scratch) / "another place" / "Resink data"
    shutil.rmtree(home_b.parent, ignore_errors=True)
    home_b.mkdir(parents=True)
    backups = Path(ARGS.scratch) / "backups not made yet"
    shutil.rmtree(backups, ignore_errors=True)
    a = b = None
    try:
        a = App(home_a, "backup-a")
        a.wait_ready()
        import_a(a, folder)
        first = a_totals(a)
        with open(folder / "orders.csv", "a", encoding="utf-8") as f:  # the next export: a fourth order
            f.write("4,Åsa Lindqvist,4.00\n")
        api(a.port, a.token(), "/api/v1/sources/scan", {"apply": True}, timeout=300)
        now = a_totals(a)
        snaps = api(a.port, a.token(), "/api/v1/tables/a.orders")["snapshots"]
        earlier = {"a.orders": snaps[0]["snapshot_id"]}
        before = a_totals(a, earlier)
        made = api(a.port, a.token(), "/api/v1/backup", {"path": str(backups), "make": True}, timeout=300)
        a.quit()
        b = App(home_b, "backup-b")
        b.wait_ready()
        check = api(b.port, b.token(), "/api/v1/restore/check", {"path": made["folder"]})
        api(b.port, b.token(), "/api/v1/restore", {"path": made["folder"]}, timeout=300)
        after_now, after_before = a_totals(b), a_totals(b, earlier)
        ok = (
            first == [3, "6.00"]
            and now == [4, "10.00"]
            and before == first
            and check.get("elsewhere") is True
            and (after_now, after_before) == (now, before)
        )
        record(
            "backup in the app, restored into another place: the same totals now and in the earlier version",
            ok,
            f"A: {first} first, {now} now, {before} in the earlier version; backup {Path(made['folder']).name} "
            f"({made['files']} files); B ({home_b.parent.name}/{home_b.name}): check says elsewhere "
            f"{check.get('elsewhere')}, {after_now} now, {after_before} in the earlier version",
        )
    finally:
        for x in (a, b):
            if x is not None and x.p.poll() is None:
                x.quit()
        kill_all()


def check_logs_clean():
    """The app's log folder (desktop.log, engine.log) holds no secrets (the access tokens), no values from the
    person's files (the A customers) and no full paths (the homes, the scratch folder, the person's home folder)."""
    tokens = {h.read_text().strip() for h in Path(ARGS.scratch).rglob("token") if h.is_file()}
    paths = {str(Path(ARGS.scratch).resolve()), str(Path.home())}
    found: dict[str, list[str]] = {"secret": [], "value": [], "path": []}
    files = [f for f in log_dir().rglob("*") if f.is_file()] if log_dir().exists() else []
    for f in files:
        text = f.read_text(encoding="utf-8", errors="replace")
        for tok in tokens:
            if tok and tok in text:
                found["secret"].append(f.name)
        for name in A_NAMES:
            if name in text:
                found["value"].append(f"{f.name}: {name}")
        for line in text.splitlines():
            if "page title: rc-" in line:  # the test probe's own lines (RESINK_DESKTOP_TEST_PROBE builds only)
                continue
            for p in paths:
                if p in line or p.replace("\\", "/") in line:
                    found["path"].append(f"{f.name}: {line.strip()[:160]}")
    record(
        "the log folder holds no secrets, no values from the files and no full paths",
        bool(files) and not any(found.values()),
        f"{len(files)} files in the log folder ({', '.join(sorted(f.name for f in files))}); "
        + "; ".join(f"{k}: {v[:3]}" for k, v in found.items() if v)
        if any(found.values())
        else f"{len(files)} files in the log folder ({', '.join(sorted(f.name for f in files))}): nothing found",
    )


def check_offline():
    """The installed app on a machine with no network at all (the Linux check runs it in a container without one),
    from its very first start: the A files are imported and read 3 orders, 6.00."""
    import socket

    reach = []
    for host, port in (("1.1.1.1", 443), ("8.8.8.8", 53)):
        try:
            socket.create_connection((host, port), timeout=3).close()
            reach.append(f"{host}:{port} reachable")
        except OSError:
            pass
    try:
        socket.getaddrinfo("github.com", 443)
        reach.append("github.com resolves")
    except OSError:
        pass
    folder = Path(ARGS.scratch) / "A files offline" / "a"
    shutil.rmtree(folder.parent, ignore_errors=True)
    shutil.copytree(Path(ARGS.fixtures) / "a", folder)
    wipe_webview_data()  # the very first start: no webview cache either
    app = App(fresh_home("offline"), "offline")
    try:
        ready = app.wait_ready()
        got = None
        if ready is not None:
            import_a(app, folder)
            got = a_totals(app)
        record(
            "with no network at all, from the first start: the A files give 3 orders and 6.00",
            not reach and got == [3, "6.00"],
            ("network: " + ", ".join(reach) if reach else "no network (no route, no name lookup)")
            + f"; UI after {ready}s; {got}",
        )
    finally:
        if app.p.poll() is None:
            app.quit()
        kill_all()


def check_engine_in_use():
    """Windows: Claude keeps `resink-catalog-engine.exe mcp` of the installed engine running, so an upgrade cannot
    replace the engine's files. The installer (shell/src-tauri/windows/hooks.nsh) must notice, never stop that
    process, and leave everything as it was; a silent install stops with an error. The app's own engine, an engine of
    another install folder and an install over the same version do not stop it."""
    if not IS_WIN or not (ARGS.upgrade_to and ARGS.downgrade_to):
        return
    exe = Path(ARGS.engine_dir) / "resink-catalog-engine.exe"
    version_file = Path(ARGS.install_dir) / "app-version.txt"
    version = lambda: version_file.read_text().strip() if version_file.exists() else None  # noqa: E731
    other = Path(ARGS.scratch) / "another-install"
    shutil.rmtree(other, ignore_errors=True)
    shutil.copytree(ARGS.engine_dir, other / "engine")

    def mcp(program: Path, tag: str) -> subprocess.Popen:
        """An MCP client's engine: started from the installed program, kept alive by an open stdin, as Claude does."""
        env = dict(os.environ, RESINK_CATALOG_HOME=str(fresh_home(tag)))
        return subprocess.Popen(
            [str(program), "mcp"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env
        )

    def stop(p: subprocess.Popen) -> None:
        if p.poll() is None:
            p.stdin.close()
            try:
                p.wait(15)
            except subprocess.TimeoutExpired:
                p.kill()

    ARGS.install(ARGS.downgrade_to)  # start from version A: the upgrade checks before leave B installed
    hook_log = Path(os.environ.get("TEMP", tempfile.gettempdir())) / "resink-catalog-install-check.log"
    hook_log.unlink(missing_ok=True)
    looked = lambda: hook_log.read_text(errors="replace").strip().splitlines()[-1:] if hook_log.exists() else []  # noqa: E731
    app = App(fresh_home("inuse-app"), "inuse-app")  # first: a new App waits for engines left over
    claude = mcp(exe, "inuse-claude")
    foreign = mcp(other / "engine" / "resink-catalog-engine.exe", "inuse-foreign")
    try:
        app.wait_ready()
        time.sleep(2)
        v0 = version()
        t = time.time()
        r = ARGS.install(ARGS.upgrade_to)
        blocked_s = time.time() - t
        record(
            "Claude uses the engine: a silent upgrade stops, changes nothing and stops no process",
            r.returncode != 0 and version() == v0 and claude.poll() is None and app.p.poll() is None,
            f"installer exit {r.returncode} after {blocked_s:.1f}s; installed version {v0} -> {version()}; "
            f"Claude's engine still running {claude.poll() is None}; the app still running {app.p.poll() is None}; "
            f"console {(r.stdout + r.stderr).strip()[:200]!r}; the installer looked: {looked()}",
        )
        stop(claude)
        t = time.time()
        r = ARGS.install(ARGS.upgrade_to)
        record(
            "after Claude quits, the upgrade goes through; the app's own engine and another install's do not stop it",
            r.returncode == 0 and version() not in (None, v0) and foreign.poll() is None,
            f"installer exit {r.returncode} after {time.time() - t:.1f}s; installed version {v0} -> {version()}; "
            f"the other install folder's engine still running {foreign.poll() is None}; "
            f"the app was running: closed by the installer {wait_gone(app.p.pid, 15) is not None}; "
            f"the installer looked: {looked()}",
        )
        v1 = version()
        r = ARGS.install(ARGS.upgrade_to)
        record(
            "the same installer again: installs, nothing in use",
            r.returncode == 0 and version() == v1,
            f"installer exit {r.returncode}; installed version {version()}",
        )
    finally:
        stop(claude)
        stop(foreign)
        if app.p.poll() is None:
            app.quit()
        kill_all()
        ARGS.install(ARGS.downgrade_to)  # the later checks expect version A installed
        shutil.rmtree(other, ignore_errors=True)


def check_upgrade():
    """Install A (already installed), import, quit, install B over it."""
    if not ARGS.upgrade_to:
        return
    home = fresh_home("upgrade")
    a = App(home, "upgrade-A")
    a.wait_ready()
    import_via_api(a)
    v_a = a.version
    a.quit()
    r = ARGS.install(ARGS.upgrade_to)
    extra = []
    if IS_LINUX:
        listed = set(
            subprocess.run(["dpkg", "-L", "resink-catalog"], capture_output=True, text=True).stdout.split("\n")
        )
        on_disk = {str(f) for f in Path(ARGS.install_dir).rglob("*")}
        extra = sorted(on_disk - listed)[:10]
    b = App(home, "upgrade-B")
    ready = b.wait_ready()
    v_b = b.version
    c = table_counts(home) if ready else {}
    tables = api(b.port, b.token(), "/api/v1/tables") if ready else None
    old = [p for p in processes() if p["pid"] != b.engine_pid and ("engine" in p["cmd"])]
    b.quit()
    ok = (
        r.returncode == 0
        and v_b is not None
        and v_b != v_a
        and ready is not None
        and c == {"orders": "1000", "events": "5000"}
        and not old
        and not extra
    )
    record(
        "upgrade A -> B over an existing install (app closed)",
        ok,
        f"{v_a} -> {v_b}; installer exit {r.returncode}; files not owned by the new package {extra}; "
        f"B loaded UI in {ready}s; rows {c}; "
        f"tables {len(tables) if isinstance(tables, list) else tables and len(tables.get('tables', []))}; "
        f"old engines running {len(old)}",
    )

    if ARGS.downgrade_to:
        check_upgrade_running(home)


def quit_pid(pid: int) -> None:
    """Quit an app process this script did not start (a restarted app), as a user does."""
    if IS_LINUX:
        subprocess.run(["wmctrl", "-c", "Resink Catalog"], check=False)
    elif IS_MAC:
        subprocess.run(
            ["osascript", "-e", 'tell application "Resink Catalog" to quit'], capture_output=True, timeout=20
        )
    else:
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", f"(Get-Process -Id {pid}).CloseMainWindow() | Out-Null"],
            check=False,
        )
    if wait_gone(pid, 15) is None:
        kill_all()


def check_upgrade_running(home: Path):
    """The new version is installed while the old one runs (dpkg, a new bundle dragged to /Applications, the
    Windows installer). The old app must notice and offer a restart; the restart must bring up the new version on
    the same catalog, with one engine and nothing of the old version left running."""
    # 1. the question itself, as a user sees it (a screenshot), noticed by the app's own 10-second check
    ARGS.install(ARGS.downgrade_to)
    a = App(home, "upgrade-running-offer")
    a.wait_ready()
    v_a, apid = a.version, a.engine_pid
    t = time.time() * 1000
    r = ARGS.install(ARGS.upgrade_to)
    alive_after_install = a.p.poll() is None
    hit = wait_log(t, r"newer version installed: \S+ \(running \S+\); restart offered", 30)
    time.sleep(2)
    f = screenshot("upgrade-restart-offered")
    took = (hit[0] - t) / 1000 if hit else None
    note = (
        f"installer exit {r.returncode}; the old app "
        + ("kept running" if alive_after_install else "was closed by the installer")
        + (f"; noticed {took:.1f}s after the install started: {hit[1]!r}" if hit else "; nothing noticed")
    )
    a.kill()
    gone = wait_gone(apid, 10) if apid else None
    record(
        "upgrade while the app runs: the old version notices and offers a restart",
        bool(hit) or not alive_after_install,
        note + f"; screenshot {f}",
        screenshot=f,
    )
    if not alive_after_install:  # the installer closed the app itself: then check that it closed it cleanly
        record(
            "upgrade while the app runs: the installer closed the old app cleanly",
            gone is not None and lock_free(home) and sqlite_ok(home),
            f"engine gone {gone is not None}; lock released {lock_free(home)}",
        )
        return

    # 2. "Restart now", from a second launch of the new version (test hook answers the question)
    ARGS.install(ARGS.downgrade_to)
    a = App(home, "upgrade-running-restart", {"RESINK_DESKTOP_TEST_UPGRADE_ANSWER": "restart"})
    a.wait_ready()
    old_shell, old_engine = a.p.pid, a.engine_pid
    ARGS.install(ARGS.upgrade_to)
    t = time.time() * 1000
    subprocess.run(ARGS.app_cmd, env=dict(os.environ, RESINK_CATALOG_HOME=str(home)), capture_output=True, timeout=60)
    restarted = wait_log(t, r"restarting into the new version \(pid (\d+)\)", 30)
    started = wait_log(t, r"shell (\S+) starting", 40)
    loaded = wait_log(started[0] if started else t, r"ui page loaded", 60) if started else None
    try:
        a.p.wait(timeout=15)
    except subprocess.TimeoutExpired:
        pass
    new_pid = int(re.search(r"pid (\d+)", restarted[1]).group(1)) if restarted else None
    v_new = re.search(r"shell (\S+) starting", started[1]).group(1) if started else None
    engines = [p for p in processes() if "engine" in p["cmd"]]
    c = table_counts(home) if loaded else {}
    ok = (
        bool(restarted)
        and v_new not in (None, v_a)
        and bool(loaded)
        and a.p.poll() is not None
        and not pid_alive(old_engine or 0)
        and len(engines) == 1
        and c == {"orders": "1000", "events": "5000"}
    )
    record(
        "upgrade while the app runs: Restart now brings up the new version",
        ok,
        f"{v_a} -> {v_new}; old app exited {a.p.poll() is not None} (pid {old_shell}), old engine gone "
        f"{not pid_alive(old_engine or 0)}; new app pid {new_pid}, UI loaded {bool(loaded)}; engines running "
        f"{len(engines)}; rows {c}",
    )
    if new_pid:
        quit_pid(new_pid)


def main():
    global ARGS
    ap = argparse.ArgumentParser()
    ap.add_argument("--app", required=True, help="the installed shell executable")
    ap.add_argument("--engine-dir", required=True, help="the installed engine folder")
    ap.add_argument("--install-dir", required=True, help="the installed app folder (for sizes)")
    ap.add_argument("--installers", nargs="*", default=[])
    ap.add_argument("--fixtures", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--scratch", default=None)
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--idle", type=int, default=30)
    ap.add_argument("--tauri-driver")
    ap.add_argument("--upgrade-to", help="installer of version B")
    ap.add_argument("--previous", help="installer of an earlier test build: an upgrade from it must keep the data")
    ap.add_argument("--downgrade-to", help="installer of version A (Linux: upgrade-while-running check)")
    ap.add_argument("--install-cmd", default="sudo dpkg -i {}", help="installs an installer file; {} is the file")
    ap.add_argument("--only", default="")
    ARGS = ap.parse_args()
    ARGS.scratch = ARGS.scratch or tempfile.mkdtemp(prefix="desktop-checks-")
    ARGS.app_cmd = [ARGS.app]
    exe = Path(ARGS.engine_dir) / ("resink-catalog-engine.exe" if IS_WIN else "resink-catalog-engine")
    ARGS.engine_cmd = [str(exe)]
    ARGS.install_cmd = ARGS.install_cmd.split()

    def install(f):
        return subprocess.run([f if x == "{}" else x for x in ARGS.install_cmd], capture_output=True, text=True)

    ARGS.install = install
    assert "RESINK_CATALOG_HOME" not in os.environ or ".resink-catalog" not in os.environ["RESINK_CATALOG_HOME"]
    checks = {
        "sizes": check_sizes,
        "selfcheck": check_selfcheck,
        "engine": check_engine_alone,
        "parent": check_exit_with_parent,
        "ui": check_ui_webdriver if (IS_LINUX and ARGS.tauri_driver) else check_ui_screens_plain,
        "outside": check_outside_webdriver if (IS_LINUX and ARGS.tauri_driver) else (lambda: None),
        "restart": check_restart_webdriver if (IS_LINUX and ARGS.tauri_driver) else (lambda: None),
        "mcp": check_mcp,
        "times": check_start_times,
        "memory": check_idle_memory,
        "single": check_single_instance,
        "cli": check_cli_and_app,
        "pick": check_pick_and_drop,
        "owner": check_owner_path,
        "window": check_one_window,
        "killimport": check_kill_during_import,
        "error": check_start_error,
        "lifecycle": check_lifecycle,
        "upgrade": check_upgrade,
        "inuse": check_engine_in_use,
        "previous": check_previous_version,
        "token": check_token_not_logged,
        "backup": check_backup_elsewhere,
        "logs": check_logs_clean,  # last: the log folder after every check
        "offline": (lambda: None),  # only on its own: --only offline, where there is no network
    }
    if ARGS.only == "offline":
        checks["offline"] = check_offline
    only = [x for x in ARGS.only.split(",") if x]
    for name, fn in checks.items():
        if only and name not in only:
            continue
        try:
            fn()
        except Exception as e:
            import traceback

            said = ""
            if isinstance(e, urllib.error.HTTPError):  # what the engine said, e.g. a refusal's sentence
                try:
                    said = f" ({e.read().decode(errors='replace')[:400]})"
                except Exception:
                    pass
            record(name, False, f"check crashed: {type(e).__name__}: {e}{said}", trace=traceback.format_exc()[-2000:])
            kill_all()
    save()
    if log_dir().exists():  # desktop.log and engine.log: no token in them (checked above), useful as evidence
        shutil.copytree(log_dir(), Path(ARGS.out) / "app-logs", dirs_exist_ok=True)
    failed = [r for r in RESULTS if r["result"] == "fail"]
    print(f"{len(RESULTS)} results, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
