import React, { Suspense, useEffect, useState } from "react";
import { BackendHealthPill } from "./components/BackendHealthPill";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { useLocalStorageFlag } from "./utils/storage";
import { WorkbenchContext, type SequenceInputPreset } from "./utils/workbenchContext";
import { useLanguage } from "./utils/language";
import { applyUiLanguage } from "./utils/uiTranslation";
import { focusedTabs, productName } from "./focusedTabs";

type TabId = (typeof focusedTabs)[number]["id"];

const paths = {
  rail: "M3 4h18v16H3z M9 4v16",
  print: "M6 9V3h12v6M6 17H3V9h18v8h-3M6 14h12v7H6z M17 11.5h1",
  language: "M2 6h12M8 3v3m3 0Q9 14 3 17M5 9q2 4 6 6m1 6 5-13 5 13m-8-4h6",
  search: "M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0Zm-2 5 6 6",
  align: "M3 5h8m4 0h6M3 12h4m4 0h10M3 19h13m4 0h1",
  database: "M4 6a8 3 0 1 1 16 0 8 3 0 1 1-16 0Zm0 0v12a8 3 0 0 0 16 0V6M4 12a8 3 0 0 0 16 0",
  pair: "M3 7h16m-4-4 4 4-4 4m6 6H5m4-4-4 4 4 4",
  check: "M3 5h18M3 11h10M3 17h5m4 0 3 3 6-8",
  exon: "M2 12h3m5 0h4m5 0h3M5 6h5v12H5zM14 6h5v12h-5z",
  cut: "M9 6a3 3 0 1 1-6 0 3 3 0 1 1 6 0ZM9 18a3 3 0 1 1-6 0 3 3 0 1 1 6 0ZM8 8l12 12M8 16 20 4",
};

function Icon({ name }: { name: keyof typeof paths }) {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={paths[name]} />
    </svg>
  );
}

export const App: React.FC = () => {
  const [language, setLanguage] = useLanguage();
  const [activeTab, setActiveTab] = useState<TabId>(focusedTabs[0].id);
  const [mountedTabs, setMountedTabs] = useState<TabId[]>([focusedTabs[0].id]);
  const [heroCollapsed, setHeroCollapsed] = useLocalStorageFlag("seqwb_ui_hero_collapsed", false);
  const [presetReversePair, setPresetReversePair] = useState<{ primer1: string; primer2: string } | null>(null);
  const [presetBlastQuery, setPresetBlastQuery] = useState<{ sequence: string; label?: string } | null>(null);
  const [presetSequenceInput, setPresetSequenceInput] = useState<SequenceInputPreset | null>(null);

  useEffect(() => {
    setMountedTabs((previous) => previous.includes(activeTab) ? previous : [...previous, activeTab]);
  }, [activeTab]);

  useEffect(() => {
    document.title = productName;
  }, []);

  useEffect(() => applyUiLanguage(language), [language]);

  const text = (ja: string, en: string) => language === "ja" ? ja : en;

  return (
    <WorkbenchContext.Provider value={{
      setActiveTab: (id) => setActiveTab(id as TabId),
      presetReversePair, setPresetReversePair,
      presetBlastQuery, setPresetBlastQuery,
      presetSequenceInput, setPresetSequenceInput,
    }}>
      <div className="app-shell">
        <header className={`app-hero ${heroCollapsed ? "is-collapsed" : ""}`}>
          <div className="brand">
            <svg className="mark" viewBox="0 0 36 36" aria-hidden="true">
              <rect width="36" height="36" rx="9" fill="#103c42" />
              <path d="M9 11h12m-6 14h12" stroke="#68e2bd" strokeWidth="3.5" />
              <path d="M24 11h4M8 25h4m-2-7h16" stroke="white" strokeWidth="3.5" />
            </svg>
            <h1>{productName.replace(" Workbench", "")}<span>Workbench</span></h1>
            <button type="button" className="rail-toggle" aria-expanded={!heroCollapsed}
              title={text(heroCollapsed ? "メニューを展開" : "メニューを折りたたむ", heroCollapsed ? "Expand menu" : "Collapse menu")}
              onClick={() => setHeroCollapsed((value) => !value)}>
              <Icon name="rail" />
            </button>
          </div>
          <nav className="tab-nav" aria-label={text("解析ツール", "Analysis tools")}>
            {focusedTabs.map((tab) => (
              <button key={tab.id} type="button" className={`tab-button ${activeTab === tab.id ? "is-active" : ""}`}
                aria-current={activeTab === tab.id ? "page" : undefined}
                aria-label={text(tab.labelJa, tab.labelEn)}
                onClick={() => setActiveTab(tab.id)}
                title={text(tab.labelJa, tab.labelEn) + " — " + text(tab.descriptionJa, tab.descriptionEn)}>
                <Icon name={tab.icon} />
                <span className="tab-label">{text(tab.labelJa, tab.labelEn)}</span>
              </button>
            ))}
          </nav>
          <div className="hero-meta">
            <button type="button" title={text("印刷 / PDF保存", "Print / Save PDF")} onClick={() => window.print()}>
              <Icon name="print" /><span>{text("印刷 / PDF保存", "Print / Save PDF")}</span>
            </button>
            <button type="button" title={language === "en" ? "日本語" : "English"} onClick={() => setLanguage(language === "en" ? "ja" : "en")}>
              <Icon name="language" /><span>{language === "en" ? "日本語" : "English"}</span>
            </button>
            <BackendHealthPill />
          </div>
        </header>
        <main className="app-main">
          <ErrorBoundary title={productName}>
            <Suspense fallback={<div className="panel-card"><p>{text("読み込み中...", "Loading...")}</p></div>}>
              {focusedTabs.map((tab) => {
                const Panel = tab.Component;
                return mountedTabs.includes(tab.id) ? (
                  <div key={tab.id} className={`panel-card ${activeTab === tab.id ? "" : "panel-hidden"}`}>
                    <Panel />
                  </div>
                ) : null;
              })}
            </Suspense>
          </ErrorBoundary>
        </main>
      </div>
    </WorkbenchContext.Provider>
  );
};
