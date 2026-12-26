"""FastAPI app. The API, Iceberg and MCP routes need the access token in an Authorization header. The web page's own
files (HTML, JS, CSS) carry no data and are served without it: the browser opens the link with the token in the URL
fragment, which is never sent to any server, and the page sends the token as a header."""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from pyiceberg.exceptions import NoSuchNamespaceError, NoSuchTableError

from . import __version__, connect, insight, sample
from .catalog import Catalog, ImportErrorForUser
from .cloud.http import CloudError
from .cloud.invitation import NotInvited
from .cloud.ui import CloudUi
from .home import default_home
from .iceberg_rest import build_router
from .mcp_server import build_server
from .query import QueryError
from .readers import detect_format
from .restore_live import LiveRestore, RestoreGate
from .restore_live import build_router as build_restore_router

PUBLIC_PATHS = frozenset({"/healthz"})
PROTECTED_PREFIXES = ("/api/", "/iceberg/", "/mcp")  # everything else is the page's own static files
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "[::1]"})


STATIC_DIR = Path(__file__).parent / "static"
NO_UI = (
    "<!doctype html><meta charset=utf-8><title>Resink Catalog</title>"
    "<body style='font:16px system-ui;max-width:40rem;margin:3rem auto;padding:0 1rem'>"
    "<h1>Resink Catalog</h1><p>The web UI is not built in this install. From a source checkout run "
    "<code>scripts/build_ui.sh</code>, or install the released package. The API works: "
    "<code>/api/v1/tables</code>, <code>/iceberg/v1/config</code>.</p>"
)


SNAPSHOT_KEYS = frozenset({"snapshot_id", "current_snapshot_id", "last_pushed_snapshot_id", "from", "to"})


def snapshot_ids_as_text(value):
    """Iceberg snapshot ids are 64-bit numbers, and a browser reads JSON numbers as doubles: past 2**53 the last digits
    are lost, and the id no longer names a snapshot. The web UI's routes send them as text; requests take either."""
    if isinstance(value, dict):
        return {
            k: str(v)
            if k in SNAPSHOT_KEYS and isinstance(v, int) and not isinstance(v, bool)
            else snapshot_ids_as_text(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [snapshot_ids_as_text(v) for v in value]
    return value


def _bearer(request: Request) -> str | None:
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    return value.strip() if scheme.lower() == "bearer" and value else None


class QueryBody(BaseModel):
    sql: str
    limit: int = 1000
    namespace: str | None = None  # default namespace for table names written without one
    as_of: dict[str, int] | None = (
        None  # 'namespace.table' -> snapshot id (a number or its text): read those tables as they were then
    )
    query_id: str | None = None  # lets the client cancel this query (POST /api/v1/query/{id}/cancel)


class RootBody(BaseModel):
    path: str


class ImportBody(BaseModel):
    root: str | None = None  # apply the proposal for this folder
    file: str | None = None  # or import one file
    source_id: int | None = None  # or import one source of a proposal
    table: str | None = None
    namespace: str | None = None  # a SQLite database file: the namespace (default: named after the file)
    column_types: dict[str, str] | None = None  # override inferred types (file or source_id only)


class TagsBody(BaseModel):
    tags: list[str]


class NoteBody(BaseModel):
    target: str | None = None  # the table itself, or 'ns.table.column'; defaults to the table in the URL
    body: str


class ReplacementsBody(BaseModel):
    root: str | None = None
    source_ids: list[int] | None = None
    file: str | None = None  # one file chosen or dropped on the page, imported at once


class TypesBody(BaseModel):
    column_types: dict[str, str]


class TableBody(BaseModel):
    table: str  # 'namespace.table'


class AnswerBody(BaseModel):
    choice: str  # one of the question's choice ids
    column: str | None = None  # to change an earlier date-order answer of an imported file: its column


class ScanBody(BaseModel):
    apply: bool = False
    dropped: str | None = None  # 'reimport' or 'forget': what to do with sources whose table was dropped


class InvitationBody(BaseModel):
    url: str


class LoginBody(BaseModel):
    workspace: str | None = None


class LogoutBody(BaseModel):
    local: bool = False  # delete the local tokens without revoking the device at accounts


class ReviewBody(BaseModel):
    tables: list[str]
    targets: dict[str, str] = {}  # data set -> 'folder.name' in the cloud (default: the same name)
    workspace: str | None = None


class SendBody(BaseModel):
    review_id: str


class SaveQueryBody(BaseModel):
    name: str
    sql: str
    namespace: str = ""
    overwrite: bool = False


class RenameBody(BaseModel):
    to: str  # 'namespace.table'


def create_app(token: str, home: Path | str | None = None) -> FastAPI:
    mcp_app = None  # built below, after `catalog` exists; its session manager must run inside our lifespan

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        async with mcp_app.router.lifespan_context(mcp_app):
            yield

    app = FastAPI(title="Resink Local Catalog", version=__version__, docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.catalog = None

    def catalog() -> Catalog:
        if app.state.catalog is None:  # opened on first use, so /healthz and /api/v1/info never touch the disk
            app.state.catalog = Catalog(home)
        return app.state.catalog

    mcp_app = build_server(catalog).streamable_http_app(streamable_http_path="/")
    cloud = CloudUi(catalog)
    home_dir = Path(home) if home else default_home()
    app.state.hold = None  # serve hands its lock over (cli.serve), so a restore can give it up and take it back
    app.state.cloud_jobs = lambda: cloud.jobs
    live = LiveRestore(app, home_dir)
    app.state.restore = live

    # inside the token check, which is added after it and so runs first
    app.add_middleware(RestoreGate, live=live, prefixes=PROTECTED_PREFIXES)

    @app.middleware("http")
    async def require_token(request: Request, call_next):
        if request.scope["path"] == "/mcp":
            request.scope["path"] = "/mcp/"  # the MCP app is mounted at /mcp; do not bounce POSTs through a redirect
        # Applies to every path, including ones that do not exist, so probing reveals nothing.
        host = request.headers.get("host", "").rsplit(":", 1)[0]
        if host not in LOOPBACK_HOSTS:  # blocks DNS rebinding
            return JSONResponse({"detail": "forbidden host"}, status_code=403)
        path = request.url.path
        if path not in PUBLIC_PATHS and (path + "/").startswith(PROTECTED_PREFIXES):
            supplied = _bearer(request)
            if supplied is None or not secrets.compare_digest(supplied, token):
                return JSONResponse(
                    {"detail": "missing or invalid access token"},
                    status_code=401,
                    headers={"WWW-Authenticate": "Bearer"},
                )
            origin = request.headers.get("origin")
            if origin and request.method not in ("GET", "HEAD"):
                if origin.split("://", 1)[-1] != request.headers.get("host"):  # a page on another port or site
                    return JSONResponse({"detail": "cross-origin request refused"}, status_code=403)
        return await call_next(request)

    @app.get("/healthz")
    def healthz() -> dict:
        return {"status": "ok"}

    @app.get("/api/v1/info")
    def info() -> dict:
        return {"name": "resink-catalog", "version": __version__}

    app.include_router(
        build_router(
            lambda: catalog().iceberg,
            on_rename=lambda old, new: catalog()._table_renamed(old, new),
            on_drop=lambda name: catalog()._table_dropped(name),
        )
    )
    app.include_router(connect.build_router(home_dir))  # the Claude desktop app
    app.include_router(build_restore_router(live))  # back up and restore, from the app's own page only
    app.mount("/mcp", mcp_app)  # MCP over HTTP, behind the same token as every other route

    @app.exception_handler(ImportErrorForUser)
    def _user_error(request: Request, exc: ImportErrorForUser):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(CloudError)
    def _cloud_error(request: Request, exc: CloudError):
        lines = [line.removeprefix("error: ") for line in exc.lines()]  # said on a page, not in a terminal
        code = 404 if isinstance(exc, NotInvited) else 400
        return JSONResponse({"detail": "\n".join(lines), "lines": lines}, status_code=code)

    @app.exception_handler(insight.InsightError)
    def _insight_error(request: Request, exc: insight.InsightError):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(QueryError)
    def _query_error(request: Request, exc: QueryError):
        where = {} if exc.position is None else {"position": exc.position}  # where in the SQL sent, for the editor
        said = {} if not exc.details else {"details": exc.details}  # DuckDB's own text, under "Details"
        return JSONResponse({"detail": str(exc), **where, **said}, status_code=400)

    @app.get("/api/v1/tables")
    def tables() -> list[dict]:
        return snapshot_ids_as_text(catalog().list_tables())

    @app.get("/api/v1/explore")
    def explore() -> dict:
        """Namespaces, tables, columns, tags and the start of notes: everything the UI's tree searches."""
        return catalog().explore()

    @app.get("/api/v1/overview")
    def overview() -> dict:
        return insight.overview(catalog())

    @app.get("/api/v1/tables/{name}/profile")
    def table_profile(name: str, sample: int = insight.PROFILE_SAMPLE_ROWS) -> dict:
        try:
            return insight.profile(catalog(), name, max(1, min(sample, 5_000_000)))
        except (NoSuchTableError, NoSuchNamespaceError):
            raise HTTPException(404, f"no such table: {name}") from None

    @app.get("/api/v1/tables/{name}/diff")
    def table_diff(name: str, from_snapshot: int, to_snapshot: int) -> dict:
        try:
            return snapshot_ids_as_text(insight.diff(catalog(), name, from_snapshot, to_snapshot))
        except (NoSuchTableError, NoSuchNamespaceError):
            raise HTTPException(404, f"no such table: {name}") from None

    @app.get("/api/v1/queries")
    def saved_queries() -> list[dict]:
        return insight.list_saved(catalog())

    @app.post("/api/v1/queries")
    def save_query(body: SaveQueryBody) -> dict:
        return insight.save_query(catalog(), body.name, body.sql, body.namespace, body.overwrite)

    @app.delete("/api/v1/queries/{query_id}")
    def delete_saved_query(query_id: int) -> dict:
        return insight.delete_saved(catalog(), query_id)

    @app.get("/api/v1/tables/{name}/sample")
    def table_sample(name: str, limit: int = 20, snapshot_id: int | None = None) -> dict:
        try:
            if snapshot_id is not None:
                return snapshot_ids_as_text(insight.sample_at(catalog(), name, snapshot_id, max(1, min(limit, 1000))))
            return catalog().sample(name, max(1, min(limit, 1000)))
        except (NoSuchTableError, NoSuchNamespaceError):
            raise HTTPException(404, f"no such table: {name}") from None

    @app.get("/api/v1/tables/{name}")
    def table(name: str, notes_after: int = 0, notes_limit: int = 50) -> dict:
        try:
            return snapshot_ids_as_text(catalog().table_info(name, notes_after, notes_limit))
        except (NoSuchTableError, NoSuchNamespaceError):
            raise HTTPException(404, f"no such table: {name}") from None

    @app.post("/api/v1/query")
    def query(body: QueryBody) -> dict:
        return catalog().query_json(body.sql, body.limit, body.namespace, body.query_id, body.as_of, with_empty=True)

    @app.post("/api/v1/query/csv")
    def query_csv(body: QueryBody) -> Response:
        """The whole result as a CSV download (up to a million rows)."""
        data, rows = catalog().query_csv(body.sql, body.namespace, body.query_id, as_of=body.as_of)
        return Response(data, media_type="text/csv", headers={"X-Row-Count": str(rows)})

    @app.post("/api/v1/query/{query_id}/cancel")
    def cancel(query_id: str) -> dict:
        return {"cancelled": catalog().cancel_query(query_id)}

    # ---- sign in and push (the CLI's flows, run here; tokens never leave the server)

    @app.get("/api/v1/cloud")
    def cloud_status() -> dict:
        return cloud.status()

    @app.post("/api/v1/cloud/invitation")
    def cloud_invite(body: InvitationBody) -> dict:
        """Settings, "I have an invitation": the one cloud request an app without an invitation answers."""
        return cloud.add_invitation(body.url)

    @app.delete("/api/v1/cloud/invitation")
    def cloud_uninvite() -> dict:
        return cloud.remove_invitation()

    @app.post("/api/v1/cloud/login")
    def cloud_login(body: LoginBody | None = None) -> dict:
        """Starts the sign-in; the answer carries the address to open. Poll GET /api/v1/cloud for the result."""
        return cloud.start_login(body.workspace if body else None)

    @app.post("/api/v1/cloud/logout")
    def cloud_logout(body: LogoutBody | None = None) -> dict:
        return cloud.logout(bool(body and body.local))

    @app.get("/api/v1/tables/{name}/push")
    def push_status(name: str) -> dict:
        try:
            return snapshot_ids_as_text(cloud.state(name))
        except (NoSuchTableError, NoSuchNamespaceError):
            raise HTTPException(404, f"no such table: {name}") from None

    @app.get("/api/v1/cloud/about")
    def cloud_about() -> dict:
        """The organisation and workspace by name, for Settings; None where the cloud does not say."""
        return cloud.about()

    @app.post("/api/v1/cloud/review")
    def cloud_review(body: ReviewBody) -> dict:
        """What Send would send, and the use of the limits. Nothing is sent."""
        return cloud.review(body.tables, body.targets or None, body.workspace)

    @app.post("/api/v1/cloud/send")
    def cloud_send(body: SendBody) -> dict:
        return cloud.send(body.review_id)

    @app.get("/api/v1/cloud/send")
    def cloud_sending() -> dict:
        return cloud.sending()

    @app.post("/api/v1/cloud/send/cancel")
    def cloud_cancel() -> dict:
        return cloud.cancel()

    @app.post("/api/v1/cloud/send/check")
    def cloud_check() -> dict:
        return cloud.check_again()

    @app.get("/api/v1/sources")
    def sources(status: str | None = None) -> list[dict]:
        return insight.annotate_sources(catalog().sources(status))

    @app.post("/api/v1/tables/{name}/tags")
    def add_tags(name: str, body: TagsBody) -> list[dict]:
        return catalog().add_tags(name, body.tags, source="user")

    @app.delete("/api/v1/tags/{tag_id}")
    def remove_tag(tag_id: int) -> dict:
        if not catalog().remove_tag(tag_id):
            raise HTTPException(404, f"no such tag: {tag_id}")
        return {"removed": tag_id}

    @app.post("/api/v1/tables/{name}/notes")
    def add_note(name: str, body: NoteBody) -> dict:
        return catalog().write_note(body.target or name, body.body, author="user")

    @app.delete("/api/v1/notes/{note_id}")
    def delete_note(note_id: int) -> dict:
        if not catalog().delete_note(note_id):
            raise HTTPException(404, f"no such note: {note_id}")
        return {"removed": note_id}

    @app.get("/api/v1/roots")
    def roots() -> list[dict]:
        return catalog().roots()

    @app.get("/api/v1/sources/{source_id}/preview")
    def source_preview(source_id: int, limit: int = 20) -> dict:
        return catalog().preview(source_id, max(1, min(limit, 200)))

    @app.post("/api/v1/sources/{source_id}/preview")
    def source_preview_with(source_id: int, body: TypesBody, limit: int = 20) -> dict:
        """The preview with other column types than the saved ones, without saving them (only an import does)."""
        return catalog().preview(source_id, max(1, min(limit, 200)), body.column_types)

    @app.get("/api/v1/sample")
    def sample_state() -> dict:
        """The sample that comes with the app: `present`, its data set folder (`namespace`, `name`), its `tables`."""
        return sample.state(catalog())

    @app.post("/api/v1/sample")
    def sample_add() -> dict:
        """Try with sample orders: its 2 files, imported into a data set folder of their own. Works offline."""
        return sample.add(catalog())

    @app.post("/api/v1/sample/next")
    def sample_next() -> list[dict]:
        """Load the next export of the sample shop: it replaces the 3 orders with 4."""
        try:
            return [sample.load_next(catalog()).as_dict()]
        except LookupError as e:
            raise HTTPException(409, str(e)) from None

    @app.delete("/api/v1/sample")
    def sample_remove() -> dict:
        """Remove what the sample made, and only that."""
        return sample.remove(catalog())

    @app.post("/api/v1/sources/replacements")
    def replacements(body: ReplacementsBody) -> list[dict]:
        """The imports of these sources (or of a folder's proposal) that would replace rows of a data set."""
        if sum(x is not None for x in (body.root, body.source_ids, body.file)) != 1:
            raise HTTPException(400, "give exactly one of `root`, `source_ids` or `file`")
        if body.file is not None:
            return catalog().file_replacements(body.file)
        return catalog().replacements(body.source_ids, body.root)

    @app.post("/api/v1/tables/{name}/rename")
    def rename_table(name: str, body: RenameBody) -> dict:
        return catalog().rename_table(name, body.to)

    @app.delete("/api/v1/tables/{name}")
    def drop_table(name: str) -> dict:
        """Drops the table and deletes its data; the files it came from stay as sources marked `dropped`."""
        return catalog().drop_table(name)

    @app.delete("/api/v1/sources/{source_id}")
    def forget_source(source_id: int) -> dict:
        """Stop tracking a file. A table imported from it is not touched."""
        return catalog().forget_source(source_id)

    @app.post("/api/v1/sources/{source_id}/types")
    def source_types(source_id: int, body: TypesBody) -> dict:
        return catalog().set_types(source_id, body.column_types)

    @app.post("/api/v1/sources/{source_id}/table")
    def source_table(source_id: int, body: TableBody) -> dict:
        """Choose the table a proposed file imports into (the way out of a `clash`)."""
        return catalog().set_table(source_id, body.table)

    @app.get("/api/v1/questions")
    def questions() -> list[dict]:
        """The files that wait for an answer before they import, each with its `question`."""
        return catalog().questions()

    @app.post("/api/v1/sources/{source_id}/answer")
    def answer(source_id: int, body: AnswerBody) -> list[dict]:
        """Answer a waiting file's question: the answer is remembered for the file and the later files of its
        export, and the files waiting on it are imported. Returns their import results."""
        return [r.as_dict() for r in catalog().answer(source_id, body.choice, body.column)]

    @app.post("/api/v1/roots")
    def add_root(body: RootBody) -> list[dict]:
        """Propose: nothing is imported until POST /api/v1/sources/import."""
        return catalog().add_folder(body.path)

    @app.post("/api/v1/sources/import")
    def import_sources(body: ImportBody) -> list[dict]:
        if sum(x is not None and x != "" for x in (body.root, body.file, body.source_id)) != 1:
            raise HTTPException(400, "give exactly one of `root`, `file` or `source_id`")
        if body.root:
            if body.column_types:
                raise HTTPException(400, "column_types apply to one file or source, not to a folder")
            return [r.as_dict() for r in catalog().import_folder(body.root)]
        if body.source_id is not None:
            if body.column_types is not None:
                catalog().set_types(body.source_id, body.column_types)
            return [catalog().import_source(body.source_id).as_dict()]
        if detect_format(Path(body.file).expanduser()) == "sqlite":
            if body.table or body.column_types:
                raise HTTPException(
                    400, "`table` and `column_types` apply to one CSV or Parquet file, not to a database"
                )
            return [r.as_dict() for r in catalog().import_database(body.file, body.namespace)]
        if detect_format(Path(body.file).expanduser()) == "xlsx":
            if body.table or body.column_types or body.namespace:
                raise HTTPException(
                    400, "`table`, `namespace` and `column_types` apply to one CSV or Parquet file, not to a workbook"
                )
            return [r.as_dict() for r in catalog().import_workbook(body.file)]
        return [catalog().import_file(body.file, body.table, body.column_types).as_dict()]

    @app.post("/api/v1/sources/scan")
    def scan(body: ScanBody | None = None) -> dict:
        return catalog().scan(apply=bool(body and body.apply), dropped=body.dropped if body else None)

    index = STATIC_DIR / "index.html"
    if (STATIC_DIR / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=STATIC_DIR / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def ui(path: str):
        """The single-page app. API and Iceberg paths that matched nothing stay 404 JSON."""
        if path.startswith(("api/", "iceberg/")):
            raise HTTPException(404, "not found")
        if not index.exists():
            return HTMLResponse(NO_UI)
        candidate = (STATIC_DIR / path).resolve()
        if path and candidate.is_file() and STATIC_DIR.resolve() in candidate.parents:
            return FileResponse(candidate)
        return FileResponse(index)  # client-side routes

    return app
