import type { Completion, CompletionContext, CompletionResult } from "@codemirror/autocomplete";

/** The columns of the tables the query reads (after FROM or JOIN), for a bare column name. CodeMirror's SQL mode
 * completes columns only after `table.`; this adds the natural case, `select Milli| from tracks`. */
export function columnSource(schema: Record<string, string[]>, defaultSchema?: string) {
  return (context: CompletionContext) => {
    const word = context.matchBefore(/[\w$]*/);
    if (!word || (word.from === word.to && !context.explicit)) return null;
    const text = context.state.doc.toString();
    const cols = new Set<string>();
    for (const m of text.matchAll(/\b(?:from|join)\s+((?:"[^"]+"|[\w$]+)(?:\.(?:"[^"]+"|[\w$]+))?)/gi)) {
      const ref = m[1].replace(/"/g, "");
      const keys = ref.includes(".")
        ? [ref]
        : defaultSchema && `${defaultSchema}.${ref}` in schema
          ? [`${defaultSchema}.${ref}`]
          : Object.keys(schema).filter((k) => k.endsWith(`.${ref}`));
      if (keys.length === 1) for (const c of schema[keys[0]] ?? []) cols.add(c);
    }
    if (cols.size === 0) return null;
    return { from: word.from, options: [...cols].map((label) => ({ label, type: "property", boost: 1 })), validFor: /^[\w$]*$/ };
  };
}


type Source = (context: CompletionContext) => CompletionResult | null | Promise<CompletionResult | null>;

/** All the completion sources of the language at the cursor, asked together and merged: a name offered by two of them
 * (the same table under `chinook.tracks` and `tracks`, a column from the schema and from the FROM list) is offered
 * once, and after a dot no SQL keywords are offered, only what can follow `alias.`. */
export async function mergeCompletions(sources: readonly unknown[], context: CompletionContext): Promise<CompletionResult | null> {
  const results = (await Promise.all(sources.map((s) => (typeof s === "function" ? (s as Source)(context) : null)))).filter(
    (r): r is CompletionResult => r !== null && r !== undefined,
  );
  if (results.length === 0) return null;
  const from = Math.min(...results.map((r) => r.from));
  const afterDot = from > 0 && context.state.sliceDoc(from - 1, from) === ".";
  const seen = new Set<string>();
  const options: Completion[] = [];
  for (const r of results) {
    for (const o of r.options) {
      if (afterDot && o.type === "keyword") continue;
      const key = o.label;
      if (seen.has(key)) continue;
      seen.add(key);
      options.push(r.from === from ? o : { ...o, apply: o.apply ?? o.label });
    }
  }
  return options.length ? { from, options, validFor: /^[\w$]*$/ } : null;
}

/** The source the editor uses: every source the SQL language registers (schema, keywords, our columns), merged. */
export const mergedSource = (context: CompletionContext) =>
  mergeCompletions(context.state.languageDataAt<unknown>("autocomplete", context.pos), context);
