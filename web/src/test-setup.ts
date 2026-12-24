import "@testing-library/jest-dom/vitest";
import { configure } from "@testing-library/react";
import { createElement, forwardRef, useImperativeHandle, useRef } from "react";
import { vi } from "vitest";

// How long findBy… and waitFor wait for the page, for every test. The default second is too short on a loaded shared
// CI machine; a page that really never shows the text still fails, only later.
configure({ asyncUtilTimeout: 5_000 });

// CodeMirror needs a real layout engine (it measures text), which jsdom does not have. The editor is replaced by a
// textarea with the same props and handle; the real editor (highlighting, autocomplete) is covered by the Playwright run.
vi.mock("./Editor", () => ({
  Editor: forwardRef(function FakeEditor(
    p: { value: string; onChange: (v: string) => void; onRun: () => void; schema: Record<string, string[]>; defaultSchema?: string },
    ref,
  ) {
    const el = useRef<HTMLTextAreaElement>(null);
    useImperativeHandle(ref, () => ({
      runText: () => {
        const t = el.current!;
        return t.selectionStart !== t.selectionEnd ? t.value.slice(t.selectionStart, t.selectionEnd) : t.value;
      },
      runStart: () => {
        const t = el.current!;
        return t.selectionStart !== t.selectionEnd ? t.selectionStart : 0;
      },
      select: (at: number, to = at) => {
        const t = el.current!;
        t.focus();
        t.setSelectionRange(at, to);
      },
      insert: (text: string) => {
        const t = el.current!;
        p.onChange(t.value.slice(0, t.selectionStart) + text + t.value.slice(t.selectionEnd));
      },
      focus: () => el.current?.focus(),
    }));
    return createElement("textarea", {
      ref: el,
      "aria-label": "SQL query",
      value: p.value,
      "data-schema": JSON.stringify(p.schema),
      "data-default-schema": p.defaultSchema ?? "",
      onChange: (e: { target: { value: string } }) => p.onChange(e.target.value),
      onKeyDown: (e: KeyboardEvent) => {
        if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
          e.preventDefault();
          p.onRun();
        }
      },
    });
  }),
}));
