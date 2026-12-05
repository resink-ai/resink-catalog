import { autocompletion, closeBrackets, completionKeymap } from "@codemirror/autocomplete";
import { defaultKeymap, history, historyKeymap } from "@codemirror/commands";
import { sql, StandardSQL } from "@codemirror/lang-sql";
import { defaultHighlightStyle, syntaxHighlighting } from "@codemirror/language";
import { Compartment, EditorState } from "@codemirror/state";
import { drawSelection, EditorView, keymap, lineNumbers, placeholder } from "@codemirror/view";
import { forwardRef, useEffect, useImperativeHandle, useRef } from "react";

export type EditorHandle = {
  /** The selected text, or the whole query when nothing is selected. */
  runText: () => string;
  insert: (text: string) => void;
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

  const language = () => sql({ dialect: StandardSQL, schema, defaultSchema, upperCaseKeywords: false });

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
          syntaxHighlighting(defaultHighlightStyle),
          autocompletion({ activateOnTyping: true }),
          lang.current.of(language()),
          placeholder("select * from namespace.table limit 10"),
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
