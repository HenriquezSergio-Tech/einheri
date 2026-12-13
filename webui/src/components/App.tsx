import { useCallback, useEffect, useMemo, useRef, useState } from "preact/hooks";
import { Api, ApiError, type ModelInfo, type SessionInfo } from "../api";
import { t } from "../strings";
import { effectiveTheme, setTheme, type Theme } from "../theme";
import { ChatView } from "./ChatView";
import { IconMenu, IconMoon, IconSun, Mark } from "./Icons";
import { InlineCode } from "./InlineCode";
import { Sidebar } from "./Sidebar";

type Phase = "loading" | "ready" | "signed-out" | "unreachable";

interface Banner {
  message: string;
  requestId: string | null;
}

export function App() {
  const api = useMemo(() => new Api(), []);
  const [phase, setPhase] = useState<Phase>("loading");
  const [session, setSession] = useState<SessionInfo | null>(null);
  const [conversationsDisabled, setConversationsDisabled] = useState(false);
  const [banner, setBanner] = useState<Banner | null>(null);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [refreshKey, setRefreshKey] = useState(0);
  const [models, setModels] = useState<ModelInfo[]>([]);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [theme, setThemeState] = useState<Theme>(() => effectiveTheme());
  const menuButton = useRef<HTMLButtonElement>(null);

  const handleError = useCallback((error: unknown) => {
    if (error instanceof ApiError) {
      switch (error.kind) {
        case "session":
          setPhase("signed-out");
          return;
        case "conversations_disabled":
          setConversationsDisabled(true);
          return;
        case "network":
          setBanner({ message: t.networkError, requestId: null });
          return;
        case "rejected":
          setBanner({ message: `${t.rejected} ${error.message}`, requestId: error.requestId });
          return;
        default:
          setBanner({ message: error.message || t.unknownError, requestId: error.requestId });
          return;
      }
    }
    setBanner({ message: t.unknownError, requestId: null });
  }, []);

  useEffect(() => {
    api
      .session()
      .then((info) => {
        setSession(info);
        setConversationsDisabled(!info.conversations_enabled);
        setPhase("ready");
        return api.json<{ models: ModelInfo[] }>("GET", "/v1/models").then((page) => setModels(page.models));
      })
      .catch((error: unknown) => {
        if (error instanceof ApiError && error.kind === "network") setPhase("unreachable");
        else if (error instanceof ApiError && error.kind === "session") setPhase("signed-out");
        else handleError(error);
      });
  }, [api, handleError]);

  // Narrow screens: the sidebar is a drawer. Esc closes it (before Esc stops a reply).
  useEffect(() => {
    if (!sidebarOpen) return;
    document.querySelector<HTMLElement>("#sidebar .new-chat")?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      setSidebarOpen(false);
      menuButton.current?.focus();
    };
    window.addEventListener("keydown", onKey, { capture: true });
    return () => window.removeEventListener("keydown", onKey, { capture: true });
  }, [sidebarOpen]);

  const toggleTheme = () => {
    const next: Theme = theme === "dark" ? "light" : "dark";
    setTheme(next);
    setThemeState(next);
  };

  const select = useCallback((id: string | null) => {
    setActiveId(id);
    setSidebarOpen(false);
  }, []);

  if (phase === "loading") {
    return <p class="splash" role="status">{t.loading}</p>;
  }
  if (phase === "signed-out" || phase === "unreachable") {
    return (
      <main class="gate">
        <div class="gate-card">
          <Mark />
          <h1>{phase === "signed-out" ? t.sessionExpiredTitle : t.appName}</h1>
          <p>
            <InlineCode text={phase === "signed-out" ? t.sessionExpired : t.networkError} />
          </p>
          <p class="note">
            <InlineCode text={t.sessionLinkNote} />
          </p>
        </div>
      </main>
    );
  }

  const themeLabel = theme === "dark" ? t.themeToLight : t.themeToDark;
  return (
    <div class={`layout${conversationsDisabled ? " no-sidebar" : ""}`}>
      <a class="skip-link" href="#composer">{t.skipToComposer}</a>
      {!conversationsDisabled && (
        <Sidebar
          api={api}
          activeId={activeId}
          refreshKey={refreshKey}
          open={sidebarOpen}
          onSelect={select}
          onError={handleError}
        />
      )}
      {sidebarOpen && (
        <button type="button" class="scrim" aria-label={t.hideSidebar} onClick={() => setSidebarOpen(false)} />
      )}
      <main class="main">
        <header class="topbar">
          {!conversationsDisabled && (
            <button
              ref={menuButton}
              type="button"
              class="icon-button menu-button"
              aria-controls="sidebar"
              aria-expanded={sidebarOpen ? "true" : "false"}
              aria-label={sidebarOpen ? t.hideSidebar : t.showSidebar}
              onClick={() => setSidebarOpen((value) => !value)}
            >
              <IconMenu />
            </button>
          )}
          <span class="version">{session ? `v${session.version}` : ""}</span>
          <button type="button" class="icon-button" aria-label={themeLabel} title={themeLabel} onClick={toggleTheme}>
            {theme === "dark" ? <IconSun /> : <IconMoon />}
          </button>
        </header>
        {conversationsDisabled && (
          <div class="banner warning" role="alert">
            <p>
              <strong>{t.conversationsDisabledTitle}.</strong> <InlineCode text={t.conversationsDisabled} />
            </p>
          </div>
        )}
        {banner !== null && (
          <div class="banner error" role="alert">
            <span>
              <InlineCode text={banner.message} />
              {banner.requestId ? ` (${t.requestId}: ${banner.requestId})` : ""}
            </span>
            <button type="button" class="button subtle" onClick={() => setBanner(null)}>{t.dismiss}</button>
          </div>
        )}
        <ChatView
          api={api}
          conversationId={activeId}
          disabled={conversationsDisabled}
          models={models}
          onConversationCreated={(id) => {
            setActiveId(id);
            setRefreshKey((key) => key + 1);
          }}
          onTurnFinished={() => setRefreshKey((key) => key + 1)}
          onError={handleError}
        />
      </main>
    </div>
  );
}
