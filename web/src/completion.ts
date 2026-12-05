import type { CompletionContext } from "@codemirror/autocomplete";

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

