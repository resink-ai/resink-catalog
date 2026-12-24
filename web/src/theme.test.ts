import css from "./styles.css?raw";
import { applyTheme, loadTheme, nextTheme } from "./theme";

afterEach(() => {
  document.documentElement.removeAttribute("data-theme");
  localStorage.clear();
});

test("dark and light set the attribute, system removes it", () => {
  applyTheme("dark");
  expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
  applyTheme("light");
  expect(document.documentElement.getAttribute("data-theme")).toBe("light");
  applyTheme("system");
  expect(document.documentElement.hasAttribute("data-theme")).toBe(false);
});

test("the choice is remembered", () => {
  applyTheme("dark");
  expect(loadTheme()).toBe("dark");
});

test("garbage in storage means system", () => {
  localStorage.setItem("rc-theme", "purple");
  expect(loadTheme()).toBe("system");
});

test("blocked storage does not break theming", () => {
  const spy = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
    throw new Error("blocked");
  });
  expect(() => applyTheme("dark")).not.toThrow();
  expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
  spy.mockRestore();
});

test("the toggle cycles through all three", () => {
  expect(nextTheme("system")).toBe("light");
  expect(nextTheme("light")).toBe("dark");
  expect(nextTheme("dark")).toBe("system");
});

// The tokens in styles.css: every text colour on every background it is used on is at least 4.5:1 (WCAG AA), in both themes.
function tokens(selector: string): Record<string, string> {
  const start = css.indexOf(`${selector} {`);
  const block = css.slice(start, css.indexOf("}", start));
  return Object.fromEntries([...block.matchAll(/--([\w-]+):\s*(#[0-9a-f]{6})/gi)].map((m) => [m[1], m[2]]));
}
const lum = (hex: string) => {
  const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255).map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
};
const ratio = (a: string, b: string) => {
  const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p);
  return (x + 0.05) / (y + 0.05);
};
const PAIRS: [string, string][] = [
  ["text", "bg"], ["text", "surface"], ["text", "surface-2"], ["text", "row"], ["text", "ok-bg"], ["text", "warn-bg"], ["text", "bad-bg"], ["text", "accent-bg"],
  ["muted", "bg"], ["muted", "surface"], ["muted", "surface-2"], ["muted", "row"],
  ["accent", "bg"], ["accent", "surface"], ["accent", "surface-2"], ["accent", "accent-bg"],
  ["accent-text", "accent"], ["accent-text", "accent-hover"],
  ["ok", "ok-bg"], ["ok", "surface"], ["warn", "warn-bg"], ["warn", "surface"], ["bad", "bad-bg"], ["bad", "surface"],
];

test.each([
  ["light", ":root"],
  ["dark", ':root[data-theme="dark"]'],
])("%s theme: text and states have at least 4.5:1 contrast", (_name, selector) => {
  const t = tokens(selector);
  for (const [fg, bg] of PAIRS) {
    expect(t[fg], `--${fg}`).toBeDefined();
    expect(t[bg], `--${bg}`).toBeDefined();
    expect(ratio(t[fg], t[bg]), `--${fg} on --${bg}`).toBeGreaterThanOrEqual(4.5);
  }
});

test("the dark theme that follows the system is the same as the chosen one", () => {
  const media = css.slice(css.indexOf('@media (prefers-color-scheme: dark)'));
  const system = Object.fromEntries([...media.slice(0, media.indexOf("}")).matchAll(/--([\w-]+):\s*([^;]+);/g)].map((m) => [m[1], m[2]]));
  const chosen = Object.fromEntries([...css.slice(css.indexOf(':root[data-theme="dark"] {')).split("}")[0].matchAll(/--([\w-]+):\s*([^;]+);/g)].map((m) => [m[1], m[2]]));
  expect(system).toEqual(chosen);
});
