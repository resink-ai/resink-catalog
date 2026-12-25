// Thin client for the local API. The access token comes from the link printed by `resink-catalog serve` (see token.ts)
// and is sent as a Bearer header; nothing is stored in a cookie.
import { rememberImport } from "./importNotes";
import { getToken } from "./token";

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    /** For a failed query: where in the SQL sent the problem is (a character offset), when the engine knows. */
    public position: number | null = null,
    /** For a failed query told in plain words: the engine's own text, shown under "Details". */
    public details: string | null = null,
  ) {
    super(message);
  }
}

export type Author = "user" | "ai";
export type Tag = { id: number; tag: string; source: Author };
export type Note = { id: number; target: string; body: string; author: Author; created_at: string };
export type TableSummary = { name: string; columns: string[]; snapshots: number; rows: number; tags: Tag[]; superseded?: string | null };
export type Snapshot = {
  snapshot_id: string; // text: a 64-bit id does not survive being a JSON number in a browser
  timestamp_ms: number;
  operation: string;
  added_records: number;
  deleted_records: number;
  total_records: number;
};
export type TableInfo = {
  name: string;
  tags: Tag[];
  notes: Note[];
  notes_total: number; // notes come a page at a time
  notes_next: number | null; // pass as notes_after for the next page
  push_ready: boolean;
  push_blockers: string[];
  schema: { name: string; type: string; required: boolean; about?: string | null; unit?: string }[]; // about: what a column the import added holds; unit: its amounts' unit
  snapshots: Snapshot[];
  location: string;
  details: Details;
  not_complete?: NotComplete; // files whose rows are not in it as it is now
};
/** Files whose rows are missing from the data sets a result read: they wait, failed, changed, or are new. */
export type NotComplete = {
  sentence: string;
  files: { source_id: number; file: string; table: string; reason: string }[];
  more: number;
};
export type ExploreColumn = { name: string; type: string; about?: string | null };
export type ExploreTable = { name: string; table: string; rows: number; columns: ExploreColumn[]; tags: string[]; notes: string[] };
export type Explore = { namespaces: { name: string; tables: ExploreTable[] }[] };
export type Details = {
  namespace: string;
  table: string;
  size_bytes: number;
  data_files: number;
  location: string;
  metadata_location: string;
  format: string;
  created_ms: number;
  last_updated_ms: number;
  last_import: string | null;
  sources: { id: number; path: string; member: string; format: string; status: string; last_import: string | null; root_id: number | null }[];
  superseded?: string | null; // "no longer updated since ...; its files now go to ..."
  last_import_notes?: { source_id: number; file: string; at: string | null; notes: string[] }[]; // kept in catalog.db
};
/** Without an invitation the app says only `{ invited: false, signed_in: false }`: the cloud is off, and nothing
 * below is sent. */
export type CloudStatus = {
  invited: boolean;
  invitation?: string;
  signed_in: boolean;
  reason?: string;
  problem?: string | null;
  device_id?: string;
  org_id?: string;
  organisation_name?: string | null; // from the service's limits answer; absent from an older service
  workspaces?: { id: string; name: string; default?: boolean }[];
  target_workspace_id?: string | null;
  accounts_url?: string | null;
  push_url?: string | null;
  login: { state: "idle" | "waiting" | "done" | "error"; url?: string | null; error?: string[] };
};
export type CloudCopy = {
  workspace_id: string;
  workspace_name: string | null;
  target: string;
  cloud_name: string;
  last_pushed_snapshot_id: string | null;
  version_ms: number | null; // when the version the cloud has was made here
  rows: number | null;
  pushed_at: string | null;
  earlier: boolean; // the cloud has an earlier version of this data set
  up_to_date: boolean;
};
export type PushState = { table: string; current_snapshot_id: string | null; targets: CloudCopy[]; sending: boolean };
export type ReviewItem = {
  table: string;
  target: string;
  cloud_name: string;
  version_id: string | null;
  version_ms: number | null;
  rows: number | null;
  size_bytes: number;
  state: "send" | "same" | "refused";
  reason: string | null;
  code: string | null;
  /** A free name in the cloud, when this data set needs another one. */
  suggest?: string | null;
  /** A file's rows are missing from this data set: the same line as above a query result. */
  not_complete?: NotComplete | null;
};
/** The organisation and workspace by name, for Settings; null where the cloud does not say. */
export type CloudAbout = { organisation_name: string | null; workspace_name: string | null };
/** What Send would send, worked out by the engine; `words` are its sentences, the same as the command line's. */
export type Review = {
  review_id: string;
  workspace_name: string | null;
  organisation_name: string | null;
  items: ReviewItem[];
  uses_bytes: number;
  words: { first: string; copy: string; destination: string; limits: string; blocked: string[]; not_complete?: string[]; free: string; preview: string };
  can_send: boolean;
};
export type Receipt = {
  table: string;
  workspace_name: string | null;
  organisation_name: string | null;
  cloud_table: string;
  version_ms: number | null;
  version_id: string | null;
  cloud_committed_at: string | null;
  cloud_snapshot_id: string | null;
  rows: number | null;
  size_bytes: number | null;
  query: string;
  query_page_url: string | null;
};
export type SendItem = {
  table: string;
  state: "waiting" | "sending" | "sent" | "not_sent" | "unknown" | "cancelled";
  reason: string | null;
  too_late: boolean;
  sent_bytes: number;
  total_bytes: number;
  receipt: Receipt | null;
};
export type SendJob = {
  state: "running" | "done";
  cancelling: boolean;
  current: string | null;
  items: SendItem[];
  summary: { kind: "running" | "sent" | "partly" | "not_sent" | "cancelled" | "unknown"; text: string };
  destination: string;
};
export type Problem = { kind: string; title: string; count: number; link: string; items: { id: number; path: string; member: string; table: string; why: string | null }[] };
export type Overview = {
  counts: { namespaces: number; tables: number; rows: number; size_bytes: number; sources: number };
  recent_imports: { table: string; path: string; member: string; rows: number | null; at: string }[];
  recent_pushes: { table: string; workspace_id: string; target: string; snapshot_id: number | null; at: string }[];
  problems: Problem[];
  /** Added folders this computer does not have (a restore from another computer): one calm line, not a warning. */
  folders_not_here?: number;
};
export type ColumnProfile = {
  name: string;
  type: string;
  nulls: number;
  null_share: number;
  distinct: number | null;
  min: string | null;
  max: string | null;
  top: { value: string; count: number }[];
  unfinished?: boolean;
  error?: string;
};
export type Profile = {
  table: string;
  rows_total: number;
  rows_profiled: number;
  sampled: boolean;
  sample_limit: number;
  seconds_limit: number;
  timed_out: boolean;
  columns: ColumnProfile[];
};
export type Diff = {
  table: string;
  from: string;
  to: string;
  rows_from: number;
  rows_to: number;
  exact: boolean;
  added: number | null;
  deleted: number | null;
  added_sample: string[][] | null;
  deleted_sample: string[][] | null;
  columns: string[] | null;
  types?: string[]; // the type of each column; the samples are text
  note: string | null;
  schema: { added: { name: string; type: string }[]; dropped: { name: string; type: string }[]; renamed: { from: string; to: string }[]; retyped: { name: string; from: string; to: string }[] };
};
export type SavedQuery = { id: number; name: string; sql: string; namespace: string; created_at: string; updated_at: string };
export type Sample = { columns: string[]; types?: string[]; rows: unknown[][] };
export type Root = { id: number; path: string; name: string; last_scan: string | null; counts: Record<string, number> };
/** What a waiting file needs the user to decide before it imports (one value read both ways, for dates). */
export type Question = {
  kind: string; // date_order, ...
  column: string | null;
  text: string;
  examples: string[];
  choices: { id: string; label: string }[];
  recommended: string | null;
  why: string;
  for_export?: string[]; // choices that hold for every file of the export, not only this one
};
/** Where the connection with the Claude desktop app stands; read again from Claude's settings file each time. */
export type ClaudeEntry = { command: string; args: string[] };
export type ClaudeStatus = {
  state: "connected" | "not_connected" | "moved" | "other" | "invalid";
  config: string; // Claude's settings file
  claude_found: boolean;
  proposed: Record<string, ClaudeEntry>; // exactly what connecting writes
  current: Record<string, unknown> | null;
  problem: string | null; // why connecting is refused (the app runs from its download), or why the file cannot be used
  backup: string | null;
};
export type AiCall = { at: string; client: string; tool: string; tables: string[]; ok: boolean };
export type AiActivity = { latest: AiCall[]; running: { pid: number; version: string; client: string }[]; old_running: { version: string }[] };
export type Source = {
  id: number;
  root_id?: number | null; // the folder it was found in; none for a file imported on its own
  path: string;
  member?: string; // the table of a SQLite database file; empty for a CSV or Parquet file
  format: string;
  target_table: string;
  mode: string;
  status: string;
  error: string | null;
  rows: number | null;
  column_types: Record<string, string>;
  changed_since_import?: boolean; // the file was modified after it was imported
  question?: Question | null; // status "waiting": the file is not imported until this is answered
  repeats_unchecked?: string | null; // why repeats are not checked for this file's export (an answer); undo: answer "recheck"
  columns_remembered?: string[]; // renamed or added columns remembered for this file's export; undo: answer "recheck_columns"
};
export type PreviewColumn = { name: string; inferred: string; type: string };
export type Preview = {
  source: Source;
  columns: PreviewColumn[];
  rows: Record<string, unknown>[];
  total_rows?: number;
  error: string | null;
  notes?: string[];
  question?: Question | null; // the file waits for this answer; the columns and rows are read without it
  /** What the import does to its data set: new (`exists` false), replaces its `rows` (overwrite) or adds to them. */
  into?: { table: string; mode: string; exists: boolean; rows: number };
};
/** An import that would replace the rows of a data set: shown first, with Replace and Cancel. */
export type Replacement = { source_id: number; path: string; member: string; table: string; rows: number };
export type ImportResult = {
  source_id: number;
  path: string;
  table: string;
  outcome: string;
  rows: number | null;
  error: string | null;
  notes?: string[]; // what was changed to make the file importable
  question?: Question | null; // outcome "waiting"
  member?: string; // the sheet of a workbook or the table of a SQLite file; "" for a CSV or Parquet file
};
export type LastBackup = { at: string; folder: string; files: number; size_bytes: number };
export type SetAside = { name: string; replaced_at: string; size_bytes: number; data_sets: number | null };
/** The sample that comes with the app (`present` false when there is none). */
export type SampleState = { present: false } | { present: true; namespace: string; name: string; folder: string; tables: string[]; next_loaded: boolean };
export type BackupState = { last: LastBackup | null; set_aside: SetAside[]; home: string };
/** `elsewhere`: made on another computer or for another data folder (the cloud sign-in and the Claude connection are
 * not in a backup, so the person signs in and connects again). */
export type BackupCheck = { created_at: string; data_sets: number | null; files: number; size_bytes: number; elsewhere?: boolean };
export type Restored = { restored: BackupCheck; moved_aside: SetAside | null };
/** `types` names each column's type (`long`, `double`, `decimal(18,2)`, `string`, ...). An exact amount (a decimal)
 * comes as text, such as "19.99", so it stays exact; its type says it is a number. */
/** `empty_tables`: the data sets the query read that have no rows at all (so no row is not a filter without a hit). */
export type QueryResult = { columns: string[]; types?: string[]; rows: unknown[][]; truncated: boolean; empty_tables?: string[]; not_complete?: NotComplete };

export const TYPE_NAMES = ["string", "long", "double", "boolean", "date", "timestamp"] as const;

async function raw(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<Response> {
  const res = await fetch(path, {
    method,
    signal,
    headers: {
      ...(getToken() ? { Authorization: `Bearer ${getToken()}` } : {}),
      ...(body === undefined ? {} : { "Content-Type": "application/json" }),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) {
    let detail = res.statusText;
    let position: number | null = null;
    let details: string | null = null;
    try {
      const data = await res.json();
      detail = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail ?? data);
      if (Number.isInteger(data.position)) position = data.position;
      if (typeof data.details === "string" && data.details) details = data.details;
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, res.status === 401 ? "Not signed in: open the link printed by `resink-catalog serve`." : detail, position, details);
  }
  return res;
}

async function call<T>(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  return (await (await raw(method, path, body, signal)).json()) as T;
}

const enc = encodeURIComponent;

/** Every import's notes are kept for its data set's page. */
const imported = (p: Promise<ImportResult[]>) =>
  p.then((r) => {
    rememberImport(r);
    return r;
  });

export const api = {
  info: () => call<{ name: string; version: string }>("GET", "/api/v1/info"),
  backupState: () => call<BackupState>("GET", "/api/v1/backup"),
  /** 404 when the folder does not exist yet: ask, then call again with `make`. */
  backup: (path: string, make = false) => call<LastBackup>("POST", "/api/v1/backup", { path, ...(make ? { make } : {}) }),
  checkBackup: (path: string) => call<BackupCheck>("POST", "/api/v1/restore/check", { path }),
  restore: (path: string) => call<Restored>("POST", "/api/v1/restore", { path }),
  goBack: (name: string) => call<Restored>("POST", `/api/v1/restore/set-aside/${enc(name)}`),
  deleteSetAside: (name: string) => call<{ set_aside: SetAside[] }>("DELETE", `/api/v1/restore/set-aside/${enc(name)}`),
  claude: () => call<ClaudeStatus>("GET", "/api/v1/connect/claude"),
  connectClaude: (replace = false) => call<ClaudeStatus>("POST", "/api/v1/connect/claude", { replace }),
  disconnectClaude: () => call<ClaudeStatus>("DELETE", "/api/v1/connect/claude"),
  aiActivity: () => call<AiActivity>("GET", "/api/v1/ai/activity?limit=20"),
  tables: () => call<TableSummary[]>("GET", "/api/v1/tables"),
  cloud: () => call<CloudStatus>("GET", "/api/v1/cloud"),
  invite: (url: string) => call<CloudStatus>("POST", "/api/v1/cloud/invitation", { url }),
  uninvite: () => call<CloudStatus>("DELETE", "/api/v1/cloud/invitation"),
  cloudLogin: (workspace?: string) => call<CloudStatus["login"]>("POST", "/api/v1/cloud/login", workspace ? { workspace } : undefined),
  cloudAbout: () => call<CloudAbout>("GET", "/api/v1/cloud/about"),
  cloudLogout: (local = false) => call<{ signed_out: boolean }>("POST", "/api/v1/cloud/logout", { local }),
  pushState: (name: string) => call<PushState>("GET", `/api/v1/tables/${enc(name)}/push`),
  review: (tables: string[], targets: Record<string, string> = {}) => call<Review>("POST", "/api/v1/cloud/review", { tables, targets }),
  send: (review_id: string) => call<SendJob>("POST", "/api/v1/cloud/send", { review_id }),
  sending: () => call<{ job: SendJob | null }>("GET", "/api/v1/cloud/send"),
  cancelSend: () => call<SendJob>("POST", "/api/v1/cloud/send/cancel"),
  checkAgain: () => call<SendJob>("POST", "/api/v1/cloud/send/check"),
  overview: () => call<Overview>("GET", "/api/v1/overview"),
  profile: (name: string, sample?: number) => call<Profile>("GET", `/api/v1/tables/${enc(name)}/profile${sample ? `?sample=${sample}` : ""}`),
  sampleAt: (name: string, snapshotId: string) => call<Sample & { snapshot_id: string }>("GET", `/api/v1/tables/${enc(name)}/sample?limit=20&snapshot_id=${snapshotId}`),
  diff: (name: string, from: string, to: string) => call<Diff>("GET", `/api/v1/tables/${enc(name)}/diff?from_snapshot=${from}&to_snapshot=${to}`),
  savedQueries: () => call<SavedQuery[]>("GET", "/api/v1/queries"),
  saveQuery: (name: string, sql: string, namespace: string, overwrite = false) => call<SavedQuery>("POST", "/api/v1/queries", { name, sql, namespace, overwrite }),
  deleteQuery: (id: number) => call<{ deleted: number }>("DELETE", `/api/v1/queries/${id}`),
  explore: () => call<Explore>("GET", "/api/v1/explore"),
  table: (name: string, notesAfter = 0) =>
    call<TableInfo>("GET", `/api/v1/tables/${enc(name)}${notesAfter ? `?notes_after=${notesAfter}` : ""}`),
  sample: (name: string) => call<Sample>("GET", `/api/v1/tables/${enc(name)}/sample?limit=20`),
  addTags: (name: string, tags: string[]) => call<unknown>("POST", `/api/v1/tables/${enc(name)}/tags`, { tags }),
  removeTag: (id: number) => call<unknown>("DELETE", `/api/v1/tags/${id}`), // by id: a tag may contain "/"
  addNote: (name: string, body: string, target?: string) =>
    call<Note>("POST", `/api/v1/tables/${enc(name)}/notes`, { body, target }),
  removeNote: (id: number) => call<unknown>("DELETE", `/api/v1/notes/${id}`),
  roots: () => call<Root[]>("GET", "/api/v1/roots"),
  sources: () => call<Source[]>("GET", "/api/v1/sources"),
  /** The files that wait for an answer before they import. */
  questions: () => call<Source[]>("GET", "/api/v1/questions"),
  sampleState: () => call<SampleState>("GET", "/api/v1/sample"),
  addSample: () => call<SampleState>("POST", "/api/v1/sample"),
  sampleNext: () => call<ImportResult[]>("POST", "/api/v1/sample/next"),
  removeSample: () => call<{ removed: string[]; kept: string[]; name?: string }>("DELETE", "/api/v1/sample"),
  addFolder: (path: string) => call<Source[]>("POST", "/api/v1/roots", { path }),
  /** With `column_types`, the file read with those types; they are not saved (only an import saves them). */
  preview: (id: number, column_types?: Record<string, string>) =>
    column_types ? call<Preview>("POST", `/api/v1/sources/${id}/preview`, { column_types }) : call<Preview>("GET", `/api/v1/sources/${id}/preview`),
  /** The imports of these sources, or of a folder's proposal, that would replace rows of a data set. */
  replacements: (of: { source_ids: number[] } | { root: string } | { file: string }) => call<Replacement[]>("POST", "/api/v1/sources/replacements", of),
  setTypes: (id: number, column_types: Record<string, string>) =>
    call<Source>("POST", `/api/v1/sources/${id}/types`, { column_types }),
  importSource: (id: number, column_types?: Record<string, string>) =>
    imported(call<ImportResult[]>("POST", "/api/v1/sources/import", { source_id: id, column_types })),
  importFolder: (root: string) => imported(call<ImportResult[]>("POST", "/api/v1/sources/import", { root })),
  /** One file, imported at once (a folder is proposed first). */
  importFile: (file: string) => imported(call<ImportResult[]>("POST", "/api/v1/sources/import", { file })),
  scan: () => call("POST", "/api/v1/sources/scan"),
  renameTable: (name: string, to: string) =>
    call<{ renamed: string; to: string; sources: number }>("POST", `/api/v1/tables/${enc(name)}/rename`, { to }),
  dropTable: (name: string) => call<{ dropped: string; sources: number }>("DELETE", `/api/v1/tables/${enc(name)}`),
  forgetSource: (id: number) => call<Source>("DELETE", `/api/v1/sources/${id}`),
  answer: (id: number, choice: string) => imported(call<ImportResult[]>("POST", `/api/v1/sources/${id}/answer`, { choice })),
  setTable: (id: number, table: string) => call<Source>("POST", `/api/v1/sources/${id}/table`, { table }),
  /** `namespace` is the default for table names written without one. */
  query: (sql: string, namespace?: string, opts: { queryId?: string; signal?: AbortSignal; asOf?: Record<string, string> } = {}) =>
    call<QueryResult>(
      "POST",
      "/api/v1/query",
      { sql, ...(namespace ? { namespace } : {}), ...(opts.queryId ? { query_id: opts.queryId } : {}), ...(opts.asOf && Object.keys(opts.asOf).length ? { as_of: opts.asOf } : {}) },
      opts.signal,
    ),
  /** Stops a running query on the server (the browser's own abort only stops waiting for it). */
  cancelQuery: (queryId: string) => call<{ cancelled: boolean }>("POST", `/api/v1/query/${enc(queryId)}/cancel`),
  /** The whole result as CSV, not only the page shown. */
  queryCsv: async (sql: string, namespace?: string, asOf?: Record<string, string>): Promise<{ blob: Blob; rows: number }> => {
    const res = await raw("POST", "/api/v1/query/csv", { sql, ...(namespace ? { namespace } : {}), ...(asOf && Object.keys(asOf).length ? { as_of: asOf } : {}) });
    return { blob: await res.blob(), rows: Number(res.headers.get("X-Row-Count") ?? 0) };
  },
};

/** Only the choices that differ from what was inferred need to be sent (and remembered). */
export function changedTypes(columns: PreviewColumn[]): Record<string, string> {
  return Object.fromEntries(columns.filter((c) => c.type !== c.inferred).map((c) => [c.name, c.type]));
}

/** Whether a column type is a number: integers, doubles and exact amounts (decimals, which come as text). */
export function isNumberType(t: string | undefined): boolean {
  return !!t && /^(long|int|integer|double|float|decimal)\b/.test(t);
}

export function formatCell(v: unknown): string {
  if (v === null || v === undefined) return "";
  if (typeof v === "object") return JSON.stringify(v);
  return String(v);
}
