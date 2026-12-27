"""Command line: `resink-catalog serve`."""

from __future__ import annotations

import argparse
import json
import socket
import sys
import webbrowser
from collections.abc import Sequence
from pathlib import Path

import uvicorn

from . import __version__
from .app import create_app
from .catalog import Catalog, ImportErrorForUser
from .home import default_home, ensure_home, init_db, load_or_create_token
from .lock import CatalogInUse, CatalogLock
from .readers import detect_format
from .store import split_name

DEFAULT_PORT = 8765
HOST = "127.0.0.1"  # the address in every link; the catalog listens only here


def _bind(port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((HOST, port))
    sock.listen(128)
    return sock


def _hold_catalog(home: Path) -> CatalogLock:
    """The lock `serve` keeps for its whole life. At start it first tries for the exclusive lock: when nobody else has
    the catalog open, it finishes an interrupted restore, removes leftovers of interrupted imports, and only then
    downgrades to shared (without a gap)."""
    from .maintenance import remove_orphans
    from .restore_journal import recover

    try:
        hold = CatalogLock(home, exclusive=True)
    except CatalogInUse:
        try:
            shared = CatalogLock(home)  # others have it open: no cleanup now
            recover(home)  # but an interrupted restore is still finished or undone before anything opens catalog.db
            return shared
        except CatalogInUse:
            raise SystemExit("error: the catalog is being restored; try again when it is done") from None
    try:
        recover(home)
        init_db(home)
        with Catalog(home, lock=False) as cat:
            n = len(remove_orphans(cat))
        if n:
            print(f"removed {n} leftover file(s) of interrupted imports", file=sys.stderr, flush=True)
    except Exception as e:  # housekeeping must never stop the server from starting
        print(f"warning: startup cleanup skipped: {e}", file=sys.stderr, flush=True)
    hold.downgrade()
    return hold


def serve(home: Path, port: int, open_browser: bool, exit_with_parent: bool = False) -> None:  # noqa: PLR0913
    ensure_home(home)
    hold = _hold_catalog(home)  # held for the life of the server, even while idle, so `restore` refuses
    init_db(home)
    from . import ai_activity

    ai_activity.mark_version(home)  # an older `mcp` process still running (Claude keeps it) now knows it is old
    token = load_or_create_token(home)
    sock = _bind(port)
    actual_port = sock.getsockname()[1]
    url = f"http://{HOST}:{actual_port}/#token={token}"  # a fragment is never sent to any server
    # First line of output is the URL; tests and scripts rely on it.
    print(f"resink-catalog {__version__} listening on {url}", flush=True)
    if open_browser:
        webbrowser.open(url)
    app = create_app(token, home)
    app.state.hold = hold  # a restore from the app gives it up for the exclusive lock and takes it back
    config = uvicorn.Config(app, log_level="warning")
    server = uvicorn.Server(config)
    if exit_with_parent:
        from .parent_watch import watch_parent

        def stop() -> None:
            server.should_exit = True  # uvicorn's own graceful stop, as on Ctrl+C

        watch_parent(stop)
    try:
        server.run(sockets=[sock])
    finally:
        if app.state.hold is not None:
            app.state.hold.release()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="resink-catalog")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("serve", help="start the local catalog on 127.0.0.1")
    p.add_argument("--port", type=int, default=DEFAULT_PORT, help="0 picks a free port")
    p.add_argument("--home", type=Path, default=None, help="data directory")
    p.add_argument("--no-browser", action="store_true", help="do not open the browser")
    p.add_argument(
        "--exit-with-parent",
        action="store_true",
        help="stop when stdin closes: for an app that starts the catalog and keeps a pipe to it open",
    )
    m = sub.add_parser("mcp", help="MCP server on stdio, for Claude Code, Codex and other MCP clients")
    m.add_argument("--home", type=Path, default=None, help="data directory")
    k = sub.add_parser("agent-kit", help="install skill files for Claude Code and Codex")
    ks = k.add_subparsers(dest="kit_command", required=True)
    ki = ks.add_parser("install", help="copy the skills to where the tools look for them")
    ki.add_argument(
        "--claude", nargs="?", const="", metavar="DIR", help="install for Claude Code (default ~/.claude/skills)"
    )
    ki.add_argument("--codex", nargs="?", const="", metavar="DIR", help="for Codex (default ~/.codex/prompts)")
    ks.add_parser("config", help="print the MCP configuration for both tools")
    cc = sub.add_parser("connect", help="connect an AI app on this computer to the catalog")
    cc.add_argument("app", choices=["claude"], help="the Claude desktop app")
    cc.add_argument("--home", type=Path, default=None, help="data directory")
    how = cc.add_mutually_exclusive_group()
    how.add_argument("--show", action="store_true", help="only show what would be written, change nothing")
    how.add_argument("--disconnect", action="store_true", help="remove this app's connection, and nothing else")
    cc.add_argument("--replace", action="store_true", help="replace a connection of the same name made elsewhere")
    b = sub.add_parser("backup", help="copy the catalog and every file it references to a new directory, consistently")
    b.add_argument("dest", type=Path, help="a new or empty directory outside the catalog's own")
    b.add_argument("--home", type=Path, default=None, help="data directory")
    r = sub.add_parser("restore", help="restore a backup made by `backup`, into any folder, also on another computer")
    r.add_argument("source", type=Path, help="the backup directory")
    r.add_argument("--home", type=Path, default=None, help="data directory")
    r.add_argument("--replace", action="store_true", help="move an existing catalog aside instead of refusing")
    c = sub.add_parser("cleanup", help="remove files left behind by interrupted imports (older than --min-age-hours)")
    c.add_argument("--home", type=Path, default=None, help="data directory")
    c.add_argument("--min-age-hours", type=float, default=24, help="leave younger files alone (default 24)")
    c.add_argument("--dry-run", action="store_true", help="only list the files")
    inv = sub.add_parser("invitation", help="add the address from a cloud preview invitation (https)")
    inv.add_argument("url", nargs="?", help="the invited address")
    inv.add_argument("--remove", action="store_true", help="remove the invitation (sign out first)")
    li = sub.add_parser("login", help="sign this computer in to the cloud preview (opens the browser)")
    li.add_argument("--accounts-url", help="sign-in address (default $RESINK_ACCOUNTS_URL, else the invited address)")
    li.add_argument("--push-url", help="sending address (default $RESINK_PUSH_URL, else the invited address)")
    li.add_argument("--workspace", help="target cloud workspace id (default: the one chosen in the browser)")
    li.add_argument("--no-browser", action="store_true", help="only print the sign-in URL")
    lo = sub.add_parser("logout", help="revoke this computer's sign-in and delete the local tokens")
    lo.add_argument("--local", action="store_true", help="only delete the local tokens (when accounts is unreachable)")
    pu = sub.add_parser("push", help="send the current version of data sets to the cloud preview, after a review")
    pu.add_argument("table", nargs="+", help="data set, 'name' or 'folder.name'")
    pu.add_argument("--home", type=Path, default=None, help="data directory")
    pu.add_argument("--workspace", help="cloud workspace id (default: chosen at sign-in)")
    pu.add_argument("--to", metavar="FOLDER.NAME", help="name in the cloud, for one data set (default: its own)")
    pu.add_argument("--yes", action="store_true", help="send without asking after the review")
    for name, help_ in (
        ("import", "import a file, or apply the proposal for a folder added with add-folder"),
        ("add-folder", "find data files in a folder and propose tables; imports nothing"),
        ("scan", "re-check all sources and folders for changes"),
        ("preview", "show the inferred column types and sample rows of a file, before importing"),
    ):
        q = sub.add_parser(name, help=help_)
        q.add_argument("--home", type=Path, default=None, help="data directory")
        q.add_argument("--json", action="store_true", help="print machine-readable output")
        if name == "import":
            q.add_argument(
                "path",
                type=Path,
                help="a CSV, Parquet or SQLite file, or a folder added with add-folder (an Excel workbook: its folder)",
            )
            q.add_argument("--table", help="target table, 'name' or 'namespace.name' (single file only)")
            q.add_argument("--namespace", help="for a SQLite database: the namespace (default: named after the file)")
            q.add_argument(
                "--type",
                action="append",
                default=[],
                metavar="COLUMN=TYPE",
                help="override an inferred column type (one file): string, long, double, boolean, date, timestamp",
            )
        elif name in ("add-folder", "preview"):
            q.add_argument("path", type=Path)
        else:
            q.add_argument("--apply", action="store_true", help="re-import the sources that changed")
            q.add_argument(
                "--reimport-dropped", action="store_true", help="import again the files whose table was dropped"
            )
            q.add_argument(
                "--forget-dropped", action="store_true", help="stop tracking the files whose table was dropped"
            )
    an = sub.add_parser("answer", help="answer the question a file waits on; the file is then imported")
    an.add_argument("source", help="the waiting file: its path, or its source id (shown by `questions`)")
    an.add_argument("choice", help="one of the choices the question lists, e.g. day_first")
    an.add_argument(
        "--column", help="to change a date order answered earlier for a file that imported: the column (if several)"
    )
    qs = sub.add_parser("questions", help="list the files that wait for an answer, with their questions")
    tb = sub.add_parser(
        "tables", help="list the tables, with their rows; a table that no longer receives files says so"
    )
    rn = sub.add_parser("rename", help="rename a table; the files it came from follow it")
    rn.add_argument("table", help="'name' or 'namespace.name'")
    rn.add_argument("to", help="the new name, 'namespace.name'")
    dr = sub.add_parser("drop", help="drop a table and delete its data; its files stay as sources, marked dropped")
    dr.add_argument("table", help="'name' or 'namespace.name'")
    dr.add_argument("--yes", action="store_true", help="do not ask first")
    fg = sub.add_parser("forget", help="stop tracking a file (or the files of a table); no table is touched")
    fg.add_argument("what", help="a table 'namespace.name', or the path of a file")
    for q in (an, qs, tb, rn, dr, fg):
        q.add_argument("--home", type=Path, default=None, help="data directory")
        q.add_argument("--json", action="store_true", help="print machine-readable output")
    return parser


def _where(s: dict) -> str:
    return s["path"] if not s.get("member") else f"{s['path']} [{s['member']}]"


# Exit code when nothing failed but some files wait for an answer (see `questions`); 1 is an error, 2 a usage error.
WAITING = 3


def _question_lines(sid: int, q: dict, indent: str = "          ") -> list[str]:
    """A waiting file's question and the command for each answer."""
    lines = [f"{indent}question: {q['text']}"]
    for c in q["choices"]:
        mark = "  (recommended: " + q["why"] + ")" if c["id"] == q.get("recommended") else ""
        lines.append(f"{indent}  resink-catalog answer {sid} {c['id']:12} # {c['label']}{mark}")
    if not q.get("recommended"):
        lines.append(f"{indent}  no choice is recommended: {q['why']}")
    return lines


def _files(n: int) -> str:
    return "1 file waits" if n == 1 else f"{n} files wait"


def _book_line(name: str, results) -> str:
    """What became of a workbook's sheets, in one line: `orders.xlsx: 2 sheets imported, 1 waits for your answer`."""
    results = [r for r in results if Path(r.path).name == name]  # not a file of its export asked to join
    n = {o: sum(r.outcome == o for r in results) for o in ("waiting", "error", "skipped")}
    done = len(results) - sum(n.values())

    def sheets(k: int) -> str:
        return f"{k} sheet" if k == 1 else f"{k} sheets"

    parts = [f"{sheets(done)} imported"] if done or not results else []
    if n["waiting"]:
        parts.append(f"{sheets(n['waiting'])} {'waits' if n['waiting'] == 1 else 'wait'} for your answer")
    if n["error"]:
        parts.append(f"{sheets(n['error'])} could not be imported")
    if n["skipped"]:
        parts.append(f"{sheets(n['skipped'])} left aside (see above why)")
    return f"{name}: " + ", ".join(parts)


def _result_lines(results) -> list[str]:
    return [
        line
        for r in results
        for line in [
            f"{r.outcome:9} {r.table:30} {r.path}"
            + (f" ({r.member})" if r.member else "")
            + (f"  ({r.error})" if r.error and not r.question else "")
        ]
        + [f"          note: {n}" for n in r.notes]
        + (_question_lines(r.source_id, r.question) if r.question else [])
    ]


def _print(args, payload, lines) -> None:
    if args.json:
        print(json.dumps(payload, indent=2, default=str))
    else:
        for line in lines:
            print(line)


def _source_id(cat: Catalog, source: str) -> int:
    if source.isdigit():
        return int(source)
    path = str(Path(source).expanduser().resolve())
    found = [s for s in cat.sources() if s["path"] == path]
    if not found:
        raise ImportErrorForUser(f"{source} is not a known file; run `resink-catalog questions` to list them")
    return next((s["id"] for s in found if s["status"] == "waiting"), found[0]["id"])


def _parse_types(pairs: list[str]) -> dict[str, str]:
    out = {}
    for pair in pairs:
        col, sep, typ = pair.rpartition("=")
        if not sep or not col:
            raise ImportErrorForUser(f"--type expects COLUMN=TYPE, got {pair!r}")
        out[col] = typ
    return out


def _preview_lines(view: dict) -> list[str]:
    lines = [
        f"{c['name']:24} {c['type']:10}" + (f" (inferred {c['inferred']})" if c["type"] != c["inferred"] else "")
        for c in view["columns"]
    ]
    if view["error"]:
        lines.append(f"error: {view['error']}")
    lines += [str(r) for r in view["rows"][:5]]
    return lines


def run_command(args) -> int:
    cat = Catalog(args.home or default_home())
    try:
        if args.command == "add-folder":
            report = cat.add_folder_report(args.path)
            found, ignored = report["sources"], report["ignored"]
            by = {k: [s for s in found if s["status"] == k] for k in {s["status"] for s in found}}
            todo = [s for s in found if s["status"] in ("proposed", "changed", "error")]
            lines = [
                f"{s['status']:9} {s['mode']:9} {s['target_table']:30} {_where(s)}"
                for s in found
                if s["status"] != "skipped"
            ]
            lines += [
                f"skipped   {'':9} {s['target_table']:30} {_where(s)}: {s['error']}" for s in by.get("skipped", [])
            ]
            if ignored:
                lines.append(
                    "not data files, ignored: " + ", ".join(f"{n} {ext}" for ext, n in sorted(ignored.items()))
                )
            for s in by.get("waiting", []):
                if s["question"]:
                    lines += _question_lines(s["id"], s["question"])
            if todo:
                lines.append(f"{len(todo)} to import. Nothing imported yet: run `resink-catalog import {args.path}`.")
            if by.get("waiting"):
                lines.append(f"{_files(len(by['waiting']))} for your answer before importing (see above).")
            if by.get("clash"):
                lines.append(
                    f"{len(by['clash'])} files want a table name that another file wants too; they are not imported "
                    "until you choose a table name for each: resink-catalog import <file> --table <ns.table>"
                )
            skipped = by.get("skipped", [])
            nothing = not [s for s in found if s["status"] != "skipped"]
            if nothing:
                lines.append(
                    f"nothing to import in {args.path}: "
                    + (
                        f"{len(skipped)} data files were skipped (see above)"
                        if skipped
                        else "no CSV, Parquet, SQLite or Excel files found"
                    )
                )
            _print(args, found, lines)
            if nothing:
                return 1
            if by.get("waiting"):
                return WAITING
        elif args.command == "import":
            types = _parse_types(args.type)
            fmt = detect_format(args.path.expanduser().resolve()) if args.path.is_file() else None
            sqlite, workbook = fmt == "sqlite", fmt == "xlsx"
            if args.path.is_dir():
                if types:
                    raise ImportErrorForUser("--type applies to one file, not to a folder")
                results = cat.import_folder(args.path)
            elif sqlite:
                if types or args.table:
                    raise ImportErrorForUser(
                        "--type and --table apply to one CSV or Parquet file; a SQLite database becomes one "
                        "namespace (use --namespace) with one table per table"
                    )
                results = cat.import_database(args.path, args.namespace)
            elif workbook:
                if types or args.table or args.namespace:
                    raise ImportErrorForUser(
                        "--type, --table and --namespace apply to one CSV or Parquet file; a workbook becomes one "
                        "table per sheet, named as when its folder is added"
                    )
                results = cat.import_workbook(args.path)
            else:
                results = [cat.import_file(args.path, args.table, types or None)]
            lines = _result_lines(results)
            asked = [r for r in results if r.outcome == "waiting"]
            if workbook:  # the line says it for the sheets
                lines.append(
                    _book_line(args.path.expanduser().resolve().name, results)
                    + (". Answer with the commands above." if asked else "")
                )
            elif asked:
                lines.append(
                    f"{_files(len(asked))} for your answer and {'was' if len(asked) == 1 else 'were'} not imported; "
                    "the others were. "
                    "Answer with the commands above."
                )
            waiting = [
                x for x in cat.sources("clash") if args.path.is_dir() and x["path"].startswith(str(args.path.resolve()))
            ]
            skipped = [
                x
                for x in cat.sources("skipped")
                if args.path.is_dir() and x["path"].startswith(str(args.path.resolve()))
            ]
            lines += [f"skipped   {x['target_table']:30} {_where(x)}: {x['error']}" for x in skipped]
            _print(args, [r.as_dict() for r in results], lines)
            for x in waiting:
                print(f"not imported (name clash) {x['target_table']:30} {x['path']}", file=sys.stderr)
            if waiting or any(r.outcome == "error" for r in results):
                return 1
            return WAITING if asked else 0
        elif args.command == "preview":
            p = args.path.expanduser().resolve()
            sid = cat.register_file(p)
            view = cat.preview(sid)
            _print(
                args,
                view,
                _preview_lines(view) + (_question_lines(sid, view["question"], "") if view["question"] else []),
            )
            return 1 if view["error"] else 0
        elif args.command == "scan":
            if args.reimport_dropped and args.forget_dropped:
                raise ImportErrorForUser("choose --reimport-dropped or --forget-dropped, not both")
            report = cat.scan(
                apply=args.apply,
                dropped="reimport" if args.reimport_dropped else "forget" if args.forget_dropped else None,
            )
            lines = [f"{k}: {len(v)}" for k, v in report.items()]
            for w in report["waiting"]:
                lines.append(f"  waiting: {w['source']}")
                lines += _question_lines(w["id"], w["question"], "    ")
            if report["dropped"] and not (args.reimport_dropped or args.forget_dropped):
                lines += [f"  dropped: {d}" for d in report["dropped"]]
                lines.append(
                    "the tables above were dropped: run `resink-catalog scan --reimport-dropped` to import their "
                    "files again, or `--forget-dropped` to stop tracking them"
                )
            _print(args, report, lines)
            if report["waiting"]:
                return WAITING
        elif args.command == "questions":
            waiting = cat.questions()
            lines = [
                line
                for s in waiting
                for line in [f"waiting   {s['target_table']:30} {_where(s)}"] + _question_lines(s["id"], s["question"])
            ]
            _print(args, waiting, lines or ["no file waits for an answer"])
            if waiting:
                return WAITING
        elif args.command == "tables":
            tables = cat.list_tables()
            lines = [
                f"{t['name']:40} {t['rows']:>10} rows" + (f"   ({t['superseded']})" if t.get("superseded") else "")
                for t in tables
            ]
            _print(args, tables, lines or ["no tables yet"])
        elif args.command == "answer":
            results = cat.answer(_source_id(cat, args.source), args.choice, args.column)
            lines = _result_lines(results)
            _print(args, [r.as_dict() for r in results], lines)
            if any(r.outcome == "error" for r in results):
                return 1
            if any(r.outcome == "waiting" for r in results):
                return WAITING
        elif args.command == "rename":
            done = cat.rename_table(args.table, args.to)
            _print(args, done, [f"renamed {done['renamed']} to {done['to']} ({done['sources']} source files follow)"])
        elif args.command == "drop":
            full = ".".join(split_name(args.table))
            if not args.yes:
                if not sys.stdin.isatty():
                    raise ImportErrorForUser(f"dropping {full} deletes its data: run again with --yes")
                if input(f"Drop {full} and delete its data? [y/N] ").strip().lower() not in ("y", "yes"):
                    print("not dropped")
                    return 1
            done = cat.drop_table(args.table)
            _print(
                args,
                done,
                [
                    f"dropped {done['dropped']}"
                    + (
                        f"; {done['sources']} source files stay, marked dropped (scan offers to import or forget them)"
                        if done["sources"]
                        else ""
                    )
                ],
            )
        elif args.command == "forget":
            done = cat.forget(args.what)
            _print(
                args,
                done,
                [f"forgot {len(done['forgotten'])} source files" + "".join(f"\n  {x}" for x in done["forgotten"])],
            )
    except ImportErrorForUser as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    return 0


CLOUD_TRANSPORT = None  # tests put a fake cloud (an httpx transport) here; None is the network


def send_command(args, device, err) -> int:
    """Review, ask, send, say what happened: the app's steps, in the terminal. Exit 0 only when every data set was
    sent or was already in the cloud; a refusal, a cancel, "partly sent" and "not known" end with 1."""
    from .cloud.push import Pusher
    from .cloud.review import receipt, receipt_lines, review, send_outcome
    from .cloud.words import CANCELLED

    if args.to and len(args.table) > 1:
        err("error: --to names one data set in the cloud; send the others separately")
        return 2
    with Catalog(args.home or default_home()) as cat:
        pusher = Pusher(cat, device, transport=CLOUD_TRANSPORT, out=err)
        try:
            rev = review(
                pusher,
                args.table,
                workspace=args.workspace,
                targets={args.table[0]: args.to} if args.to else None,
                where="cli",
            )
            for line in rev.lines(asks=not args.yes):
                print(line)
            if not rev.to_send:
                same = all(i.state == "same" for i in rev.items)
                return 0 if same else 1
            if not rev.can_send:
                return 1
            if not args.yes:
                if not sys.stdin.isatty():
                    err("Not sent: run again with --yes to send without asking.")
                    return 1
                if input("Send? [y/N] ").strip().lower() not in ("y", "yes"):
                    print(CANCELLED)
                    return 1
            results: list[tuple[str, str, str]] = []  # (data set, sent | not_sent | unknown, what to say)
            for item in rev.to_send:
                print(f"Sending {item.table}…", flush=True)
                try:
                    pusher.send(item.plan)
                except Exception as e:  # a refusal, a broken answer or an error here: said as what it means
                    how, said = send_outcome(
                        item.plan.report,
                        e,
                        where="cli",
                        workspace=rev.workspace_name or "",
                        cloud=item.cloud_name,
                        local=item.table,
                    )
                    if how != "sent":
                        results.append((item.table, how, said))
                        continue
                results.append((item.table, "sent", "\n".join(receipt_lines(receipt(pusher, item, rev)))))
        finally:
            pusher.close()
    for i in rev.items:
        if i.state == "same":
            results.append((i.table, "same", f"{i.table}: already in the cloud, nothing was sent."))
        elif i.state == "refused":
            results.append((i.table, "not_sent", f"{i.table}: {i.reason}"))
    print()
    for _, _, said in results:
        print(said)
    sent = [t for t, how, _ in results if how in ("sent", "same")]
    print()
    print(summary(results))
    return 0 if len(sent) == len(results) else 1


def summary(results: list[tuple[str, str, str]]) -> str:
    """Sent / Partly sent: 1 of 2 data sets / Not sent, naming which."""
    sent = [t for t, how, _ in results if how == "sent"]
    ok = [t for t, how, _ in results if how in ("sent", "same")]
    unknown = [t for t, how, _ in results if how == "unknown"]
    failed = [t for t, how, _ in results if how == "not_sent"]
    if len(ok) == len(results):
        if not sent:
            return "Already in the cloud: nothing was sent."
        return "Sent." if len(results) == 1 else f"Sent: {len(sent)} data sets."
    if not ok and not unknown:
        return "Not sent." if len(results) == 1 else f"Not sent: none of {len(results)} data sets."
    parts = [f"Partly sent: {len(ok)} of {len(results)} data sets."] if ok else []
    if ok:
        parts.append(f"Sent: {', '.join(ok)}.")
    if failed:
        parts.append(f"Not sent: {', '.join(failed)}.")
    if unknown:
        parts.append(f"Not known yet: {', '.join(unknown)}.")
    return " ".join(parts)


def invitation_command(args) -> int:
    from .cloud.invitation import invited_address, remove_invitation, save_invitation
    from .cloud.signin import Device

    def signed_in() -> bool:
        try:
            Device.load()
        except Exception:
            return False
        return True

    if args.remove or not args.url:
        current = invited_address()
        if not args.remove:
            print(f"invitation: {current}" if current else "no invitation")
            return 0
        if current and signed_in():
            print("Sign out before you remove the invitation: resink-catalog logout", file=sys.stderr)
            return 1
        remove_invitation()
        print("invitation removed")
        return 0
    if invited_address() and signed_in():
        print("Sign out before you change the invitation: resink-catalog logout", file=sys.stderr)
        return 1
    url = save_invitation(args.url)
    print(f"invitation added for {url}; sign in with: resink-catalog login")
    return 0


def cloud_command(args) -> int:
    from .cloud.http import CloudError
    from .cloud.invitation import require_invitation
    from .cloud.signin import Device, login, logout

    def err(line: str) -> None:
        print(line, file=sys.stderr, flush=True)

    try:
        if args.command == "invitation":
            return invitation_command(args)
        require_invitation()
        if args.command == "login":
            d = login(
                args.accounts_url,
                args.push_url,
                workspace=args.workspace,
                transport=CLOUD_TRANSPORT,
                open_browser=None if args.no_browser else webbrowser.open,
                out=err,
            )
            names = {w["id"]: w["name"] for w in d.info["workspaces"]}
            ws = d.info["target_workspace_id"]
            print(f"Signed in. Data sets are sent to the workspace {names.get(ws, ws) or 'not chosen'}.")
            return 0
        device = Device.load(transport=CLOUD_TRANSPORT)
        if args.command == "logout":
            logout(device, local_only=args.local)
            print("Signed out." + (" This computer's sign-in was deleted here only." if args.local else ""))
            return 0
        return send_command(args, device, err)
    except CloudError as e:
        for line in e.lines():
            err(line)
        return 1


def connect_command(args: argparse.Namespace) -> int:
    from . import connect

    home = ensure_home(args.home or default_home())
    try:
        if args.show:
            st = connect.status(home)
            print(f"Claude's settings file: {st['config']}")
            print(f"Now: {st['state'].replace('_', ' ')}")
            print("This entry would be written under mcpServers, and nothing else is changed:")
            print(json.dumps(st["proposed"], indent=2))
            if st["problem"]:
                print(st["problem"])
            return 0
        st = connect.disconnect(home) if args.disconnect else connect.connect(home, args.replace)
    except connect.NotOurs as e:
        print(f"{e} Run again with --replace to do so.", file=sys.stderr)
        return 1
    except connect.ConnectError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if args.disconnect:
        print("Disconnected: this app's entry was removed from Claude's settings. Quit Claude and open it again.")
    else:
        print("Connected. Quit Claude completely and open it again; then ask it: what data sets do I have?")
    if st["backup"]:
        print(f"The settings file as it was before the first change: {st['backup']}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command in ("invitation", "login", "logout", "push"):
        return cloud_command(args)
    if args.command == "agent-kit":
        from . import agent_kit

        if args.kit_command == "config":
            print(agent_kit.MCP_CONFIG, end="")
            return 0
        if args.claude is None and args.codex is None:
            print("error: choose --claude and/or --codex", file=sys.stderr)
            return 2
        written = []
        if args.claude is not None:
            written += agent_kit.install_claude(Path(args.claude) if args.claude else None)
        if args.codex is not None:
            written += agent_kit.install_codex(Path(args.codex) if args.codex else None)
        for p in written:
            print(p)
        return 0
    if args.command == "mcp":
        from . import ai_activity
        from .mcp_server import build_server

        cat = Catalog(args.home or default_home())
        with ai_activity.Running(cat.home) as running:  # so the app can say "quit Claude" when that is what blocks
            build_server(lambda: cat, running).run("stdio")  # stdout carries the protocol: nothing else may print
        return 0
    if args.command == "connect":
        return connect_command(args)
    if args.command in ("backup", "restore"):
        from .backup import BackupError, backup, restore

        try:
            if args.command == "backup":
                m = backup(args.home or default_home(), args.dest)
                print(f"backed up {len(m['files'])} files and catalog.db to {args.dest}")
            else:
                m = restore(args.source, args.home or default_home(), replace=args.replace)
                print(f"restored {len(m['files'])} files and catalog.db to {args.home or default_home()}")
        except BackupError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        return 0
    if args.command == "cleanup":
        from .maintenance import CleanupRefused, cleanup

        try:
            files = cleanup(args.home or default_home(), args.min_age_hours * 3600, args.dry_run)
        except CleanupRefused as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        for f in files:
            print(f"{'would remove' if args.dry_run else 'removed'} {f}")
        print(f"{len(files)} file(s)")
        return 0
    if args.command == "serve":
        serve(args.home or default_home(), args.port, not args.no_browser, args.exit_with_parent)
        return 0
    return run_command(args)


if __name__ == "__main__":
    sys.exit(main())
