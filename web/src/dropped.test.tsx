import { createElement, useCallback, useState } from "react";
import { createRoot } from "react-dom/client";
import { DROPPED, useDroppedPaths } from "./desktop";

function Target() {
  const [got, setGot] = useState<string[]>([]);
  useDroppedPaths(useCallback((p: string[]) => setGot(p), []));
  return createElement("p", { id: "target" }, got.join(",") || "nothing yet");
}

// A drop that comes the moment the screen shows must not be lost. The screen is put on the page without act(),
// as in the app; the drop is sent as soon as its text is in the page, before React's later work has run.
test("a drop that comes as soon as the screen shows is not lost", async () => {
  const was = (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT;
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = false;
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  try {
    await new Promise<void>((shown) => {
      const seen = new MutationObserver(() => {
        if (!host.querySelector("#target")) return;
        seen.disconnect();
        window.dispatchEvent(new CustomEvent(DROPPED, { detail: ["/d/exports"] }));
        shown();
      });
      seen.observe(host, { childList: true, subtree: true });
      root.render(createElement(Target));
    });
    await vi.waitFor(() => expect(host.textContent).toBe("/d/exports"));
  } finally {
    root.unmount();
    host.remove();
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = was;
  }
});
