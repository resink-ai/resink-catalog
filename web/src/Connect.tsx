import { useCallback, useEffect, useState } from "react";
import { api, type AiActivity, type AiCall, type ClaudeStatus } from "./api";
import { Badge, ErrorNote, OutsideLink } from "./components";
import { splitName } from "./TablesView";

const CONNECTED_KEY = "rc-claude-connected"; // this browser connected once: a missing entry is then "not connected any more"
const POLL_MS = 5000;

/** What a tool call did, in words: "read your list of data sets". */
export function callWords(c: AiCall): string {
  const names = c.tables.map((t) => splitName(t).short);
  const these = names.length ? names.join(", ") : "a data set";
  switch (c.tool) {
    case "list_tables":
      return "read your list of data sets";
    case "describe_table":
      return `looked at ${these}`;
    case "sample_table":
      return `read some rows of ${these}`;
    case "query_sql":
      return names.length ? `ran a query on ${these}` : "ran a query";
    case "list_sources":
      return "read the list of your files";
    case "list_saved_queries":
    case "get_saved_query":
      return "read your saved queries";
    case "write_note":
      return `added a note to ${these}`;
    case "add_tags":
      return `added tags to ${these}`;
    default:
      return `used ${c.tool}`;
  }
}

export const appName = (client: string) => (/claude/i.test(client) ? "Claude" : client || "An AI app");

/** "5 seconds ago", "3 minutes ago", or the date. */
export function ago(at: string, now = Date.now()): string {
  const s = Math.max(0, Math.round((now - new Date(at).getTime()) / 1000));
  if (s < 60) return s <= 1 ? "just now" : `${s} seconds ago`;
  const m = Math.round(s / 60);
  if (m < 60) return m === 1 ? "1 minute ago" : `${m} minutes ago`;
  const h = Math.round(m / 60);
  if (h < 24) return h === 1 ? "1 hour ago" : `${h} hours ago`;
  return new Date(at).toLocaleString();
}

/** A command or a block to paste into another tool. */
function Copyable({ label, text }: { label: string; text: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="copyable">
      <div className="row between">
        <strong>{label}</strong>
        <button
          type="button"
          onClick={() =>
            navigator.clipboard?.writeText(text).then(
              () => setCopied(true),
              () => setCopied(false),
            )
          }
        >
          {copied ? "Copied" : "Copy"}
        </button>
      </div>
      <pre aria-label={label}>
        <code>{text}</code>
      </pre>
    </div>
  );
}

const quote = (s: string) => (/[\s"']/.test(s) ? `"${s.replace(/"/g, '\\"')}"` : s);

/**
 * Connect: let the Claude desktop app read the data sets. The engine writes one entry, ours, in Claude's settings
 * file and shows it first. The connection is claimed only when a call from Claude has really arrived.
 */
export function Connect() {
  const [st, setSt] = useState<ClaudeStatus | null>(null);
  const [activity, setActivity] = useState<AiActivity | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [now, setNow] = useState(Date.now());
  const [once, setOnce] = useState(() => localStorage.getItem(CONNECTED_KEY) === "1");

  const load = useCallback(() => {
    api.claude().then(setSt, (e) => setError((e as Error).message));
    api.aiActivity().then(setActivity, () => setActivity(null));
    setNow(Date.now());
  }, []);
  useEffect(() => {
    load(); // Claude may rewrite its file: read it again each time this screen opens, and while it is open
    const t = setInterval(load, POLL_MS);
    return () => clearInterval(t);
  }, [load]);

  const act = async (fn: () => Promise<ClaudeStatus>, connected: boolean) => {
    setBusy(true);
    setError(null);
    try {
      setSt(await fn());
      localStorage.setItem(CONNECTED_KEY, connected ? "1" : "0");
      setOnce(connected);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  if (!st) return error ? <ErrorNote error={error} /> : <p className="muted">Loading…</p>;
  const entry = st.proposed["resink-catalog"];
  const fromClaude = (activity?.latest ?? []).filter((c) => /claude/i.test(c.client));
  const last = fromClaude[0];
  const others = [entry.command, ...entry.args].map(quote).join(" ");
  const json = JSON.stringify({ mcpServers: st.proposed }, null, 2);
  const change = (
    <details className="dev">
      <summary>What is added to Claude's settings</summary>
      <p className="small">
        In <code>{st.config}</code>, this entry and nothing else. The other settings stay as they are, and a copy of the file is kept
        before the first change.
      </p>
      <pre aria-label="The entry">
        <code>{JSON.stringify(st.proposed, null, 2)}</code>
      </pre>
    </details>
  );

  return (
    <div className="connect">
      <h2>Connect</h2>
      <section className="card connect-claude" aria-labelledby="claude-title">
        <div className="row between">
          <h3 id="claude-title">Claude desktop app</h3>
          {st.state === "connected" && <Badge tone="ok">Connected</Badge>}
          {st.state === "not_connected" && once && <Badge tone="warn">Not connected any more</Badge>}
          {(st.state === "moved" || st.state === "other" || st.state === "invalid") && <Badge tone="warn">Needs your attention</Badge>}
        </div>
        <p className="what-claude-sees">
          When you ask Claude a question, it can read every data set here: the names, the columns, the rows it asks for, and your notes.
          What it reads is sent to Anthropic, the company behind Claude, as part of your chat, like anything you type. Claude can add
          notes and tags, always marked “Written by AI”. It cannot import, change or delete your data, and your files are never changed.
        </p>
        <ErrorNote error={error} />

        {st.state === "not_connected" && (
          <>
            {once && <p>Claude's settings no longer have this connection; Claude may have rewritten its file. Connect again to bring it back.</p>}
            {!st.claude_found && (
              <p className="muted">
                The Claude app was not found on this computer. <OutsideLink href="https://claude.ai/download">Get the Claude app</OutsideLink>, open
                it once, then come back here.
              </p>
            )}
            {st.problem ? (
              <p className="warn-text">{st.problem}</p>
            ) : (
              <button className="primary" aria-busy={busy || undefined} onClick={() => !busy && void act(() => api.connectClaude(), true)}>
                {busy ? "Connecting…" : "Connect Claude"}
              </button>
            )}
            {change}
          </>
        )}

        {st.state === "moved" && (
          <>
            <p>Claude's connection points to another place of this app or of your data, so Claude cannot reach it. Repair it to point here.</p>
            {st.problem ? (
              <p className="warn-text">{st.problem}</p>
            ) : (
              <button className="primary" aria-busy={busy || undefined} onClick={() => !busy && void act(() => api.connectClaude(), true)}>
                Repair the connection
              </button>
            )}
            {change}
          </>
        )}

        {st.state === "other" && (
          <>
            <p>Claude already has a connection called “resink-catalog” that this app did not make. Replace it with this app's connection?</p>
            <pre aria-label="The connection there now">
              <code>{JSON.stringify(st.current, null, 2)}</code>
            </pre>
            <button aria-busy={busy || undefined} onClick={() => !busy && void act(() => api.connectClaude(true), true)}>
              Replace it
            </button>
            {change}
          </>
        )}

        {st.state === "invalid" && <p className="warn-text">{st.problem}</p>}

        {st.state === "connected" && (
          <>
            <section className="proof" aria-label="Last seen">
              {last ? (
                <p>
                  <Badge tone="ok">{appName(last.client)}</Badge> {callWords(last)} {ago(last.at, now)}.
                </p>
              ) : (
                <p>
                  <strong>Waiting for Claude's first question.</strong> Quit Claude completely and open it again, then ask it: “What data sets do I
                  have?”
                </p>
              )}
            </section>
            {(activity?.old_running.length ?? 0) > 0 && (
              <p className="warn-text">Claude still runs an older version of this app. Quit Claude completely and open it again.</p>
            )}
            {fromClaude.length > 1 && (
              <details>
                <summary>Recent use by Claude</summary>
                <ul className="small">
                  {fromClaude.slice(0, 10).map((c, i) => (
                    <li key={`${c.at}-${i}`}>
                      {callWords(c)}, {ago(c.at, now)}
                      {c.ok ? "" : " (it did not work)"}
                    </li>
                  ))}
                </ul>
              </details>
            )}
            <div className="row">
              <button aria-busy={busy || undefined} onClick={() => !busy && void act(() => api.disconnectClaude(), false)}>
                Disconnect
              </button>
              <span className="muted small">Removes only this app's entry from Claude's settings. Quit Claude and open it again afterwards.</span>
            </div>
          </>
        )}
      </section>

      <section className="card" aria-labelledby="other-tools">
        <h3 id="other-tools">Other AI tools</h3>
        <p className="muted small">For tools that run on this computer and read local MCP servers. The same words above apply to what they read.</p>
        <Copyable label="Claude Code" text={`claude mcp add resink-catalog -- ${others}`} />
        <Copyable label="Cursor and other tools (MCP settings)" text={json} />
      </section>
    </div>
  );
}
