import { useEffect, useState } from "react";
import { Connect } from "./Connect";
import { FoldersView } from "./FoldersView";
import { attentionText, Health, useHealth } from "./Health";
import { Home } from "./Home";
import { QuestionPage } from "./QuestionPanel";
import { SendPage } from "./SendPage";
import { Icon, type IconName } from "./icons";
import { Settings } from "./Settings";
import { SqlView } from "./SqlView";
import { TablesView } from "./TablesView";
import { applyTheme, loadTheme, nextTheme, type Theme } from "./theme";
import { usePath } from "./useRoute";

const THEME_LABEL: Record<Theme, string> = { system: "Theme: system", light: "Theme: light", dark: "Theme: dark" };
const THEME_ICON: Record<Theme, IconName> = { system: "monitor", light: "sun", dark: "moon" };

export type Section = "home" | "tables" | "folders" | "question" | "send" | "sql" | "connect" | "settings";

/** The place for a path (already moved to its new address by `usePath`). */
export function sectionOf(path: string): Section {
  if (path === "/data/folders") return "folders";
  if (/^\/data\/question\/\d+$/.test(path)) return "question";
  if (path === "/data" || path.startsWith("/data/")) return "tables";
  if (path === "/send") return "send";
  if (path.startsWith("/queries")) return "sql";
  if (path.startsWith("/connect")) return "connect";
  if (path.startsWith("/settings")) return "settings";
  return "home";
}

/** The main places, in the order of the sidebar. A place shows only once its screen exists. */
const NAV: { to: string; label: string; icon: IconName; sections: Section[] }[] = [
  { to: "/", label: "Home", icon: "home", sections: ["home"] },
  { to: "/data", label: "Data", icon: "data", sections: ["tables", "folders", "question", "send"] },
  { to: "/queries", label: "Queries", icon: "query", sections: ["sql"] },
  { to: "/connect", label: "Connect", icon: "plug", sections: ["connect"] },
  { to: "/settings", label: "Settings", icon: "gear", sections: ["settings"] },
];

export function App() {
  const [path, go, search] = usePath();
  const [theme, setTheme] = useState<Theme>(loadTheme);
  useEffect(() => applyTheme(theme), [theme]);

  const health = useHealth(path);
  const section = sectionOf(path);
  const selected = section === "tables" && path.startsWith("/data/") ? decodeURIComponent(path.slice("/data/".length)) : null;
  const link = (to: string, label: string, current: boolean, extra?: React.ReactNode, icon?: IconName) => (
    <a href={to} aria-current={current ? "page" : undefined} onClick={(e) => { e.preventDefault(); go(to); }}>
      {icon && <Icon name={icon} />}
      <span>{label}</span>
      {extra}
    </a>
  );

  return (
    <div className="shell">
      <a className="skip" href="#main">Skip to the page</a>
      <aside className="side">
        <div className="brand">
          <span className="logo" aria-hidden="true"><Icon name="logo" /></span>
          <strong>Resink</strong>
        </div>
        <nav aria-label="Main" className="nav">
          {NAV.map((n) => (
            <span key={n.to}>
              {link(
                n.to,
                n.label,
                n.sections.includes(section),
                n.label === "Data" && health && health.attention > 0 ? (
                  <span className="count" aria-label={attentionText(health.attention)} title={attentionText(health.attention)}>
                    <Icon name="warn" />
                    {health.attention}
                  </span>
                ) : undefined,
                n.icon,
              )}
            </span>
          ))}
        </nav>
        <div className="side-foot">
          <Health state={health} go={go} />
          <button className="ghost theme-btn" onClick={() => setTheme(nextTheme(theme))} aria-label={`${THEME_LABEL[theme]}. Click to change.`}>
            <Icon name={THEME_ICON[theme]} />
            {THEME_LABEL[theme]}
          </button>
        </div>
      </aside>
      <main id="main" tabIndex={-1}>
        {(section === "tables" || section === "folders" || section === "question") && (
          <nav aria-label="Data" className="subnav">
            {link("/data", "Data sets", section === "tables")}
            {link("/data/folders", "Folders", section === "folders" || section === "question")}
          </nav>
        )}
        {section === "home" && <Home go={go} />}
        {section === "tables" && <TablesView selected={selected} go={go} />}
        {section === "folders" && <FoldersView key={search} go={go} search={search} />}
        {section === "question" && <QuestionPage key={path} id={Number(path.slice("/data/question/".length))} go={go} />}
        {section === "send" && <SendPage key={search} search={search} go={go} />}
        {section === "sql" && <SqlView key={search} search={search} go={go} />}
        {section === "connect" && <Connect />}
        {section === "settings" && <Settings theme={theme} setTheme={setTheme} />}
      </main>
    </div>
  );
}
