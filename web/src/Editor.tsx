import { autocompletion, closeBrackets, completionKeymap } from "@codemirror/autocomplete";
import { defaultKeymap, history, historyKeymap } from "@codemirror/commands";
import { sql, StandardSQL } from "@codemirror/lang-sql";
import { HighlightStyle, syntaxHighlighting } from "@codemirror/language";
import { tags as t } from "@lezer/highlight";
import { Compartment, EditorState } from "@codemirror/state";
import { drawSelection, EditorView, keymap, lineNumbers, placeholder } from "@codemirror/view";
import { columnSource, mergedSource } from "./completion";
import { forwardRef, useEffect, useImperativeHandle, useRef } from "react";

/** Colours come from the page's own variables, so the editor follows the light and dark themes. */
const highlight = HighlightStyle.define([
  { tag: [t.keyword, t.operatorKeyword, t.modifier], color: "var(--accent)", fontWeight: "600" },
  { tag: [t.string, t.special(t.string)], color: "var(--ok)" },
  { tag: [t.number, t.bool, t.null], color: "var(--warn)" },
  { tag: [t.lineComment, t.blockComment], color: "var(--muted)", fontStyle: "italic" },
  { tag: [t.typeName, t.standard(t.name), t.function(t.variableName)], color: "var(--info)" },
  { tag: [t.operator, t.punctuation], color: "var(--muted)" },
]);

export type EditorHandle = {
  /** The selected text, or the whole query when nothing is selected. */
  runText: () => string;
  /** Where the text `runText` gives starts in the whole query. */
  runStart: () => number;
  insert: (text: string) => void;
  /** Put the cursor at `at`, select up to `to`, and scroll there. */
  select: (at: number, to?: number) => void;
  focus: () => void;
};
export type EditorProps = {
  value: string;
  onChange: (v: string) => void;
  onRun: () => void;
  /** "namespace.table" to its columns; completes namespaces, tables and columns. */
  schema: Record<string, string[]>;
  defaultSchema?: string;
};

/** SQL editor on CodeMirror 6: syntax highlighting, autocomplete of namespaces, tables and columns, Ctrl+Enter to run. */
export const Editor = forwardRef<EditorHandle, EditorProps>(function Editor({ value, onChange, onRun, schema, defaultSchema }, ref) {
  const host = useRef<HTMLDivElement>(null);
  const view = useRef<EditorView | null>(null);
  const lang = useRef(new Compartment());
  const cb = useRef({ onChange, onRun });
  cb.current = { onChange, onRun };

  const language = () => {
    const l = sql({ dialect: StandardSQL, schema, defaultSchema, upperCaseKeywords: false });
    return [l, l.language.data.of({ autocomplete: columnSource(schema, defaultSchema) })];
  };

  useEffect(() => {
    const v = new EditorView({
      parent: host.current!,
      state: EditorState.create({
        doc: value,
        extensions: [
          lineNumbers(),
          history(),
          drawSelection(),
          closeBrackets(),
          syntaxHighlighting(highlight),
          autocompletion({ activateOnTyping: true, override: [mergedSource] }),
          lang.current.of(language()),
          placeholder("select * from folder.name limit 10"),
          keymap.of([{ key: "Mod-Enter", run: () => (cb.current.onRun(), true) }, ...completionKeymap, ...historyKeymap, ...defaultKeymap]),
          EditorView.contentAttributes.of({ "aria-label": "SQL query", spellcheck: "false" }),
          EditorView.updateListener.of((u) => {
            if (u.docChanged) cb.current.onChange(u.state.doc.toString());
          }),
        ],
      }),
    });
    view.current = v;
    return () => v.destroy();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    view.current?.dispatch({ effects: lang.current.reconfigure(language()) });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [schema, defaultSchema]);

  useEffect(() => {
    const v = view.current;
    if (v && v.state.doc.toString() !== value) v.dispatch({ changes: { from: 0, to: v.state.doc.length, insert: value } });
  }, [value]);

  useImperativeHandle(ref, () => ({
    runText: () => {
      const v = view.current!;
      const sel = v.state.selection.main;
      return sel.empty ? v.state.doc.toString() : v.state.sliceDoc(sel.from, sel.to);
    },
    runStart: () => {
      const sel = view.current!.state.selection.main;
      return sel.empty ? 0 : sel.from;
    },
    select: (at, to = at) => {
      const v = view.current!;
      const len = v.state.doc.length;
      const a = Math.min(Math.max(at, 0), len);
      v.dispatch({ selection: { anchor: a, head: Math.min(Math.max(to, a), len) }, scrollIntoView: true });
      v.focus();
    },
    insert: (text) => {
      const v = view.current!;
      const sel = v.state.selection.main;
      v.dispatch({ changes: { from: sel.from, to: sel.to, insert: text }, selection: { anchor: sel.from + text.length } });
      v.focus();
    },
    focus: () => view.current?.focus(),
  }));

  return <div className="editor" ref={host} />;
});
