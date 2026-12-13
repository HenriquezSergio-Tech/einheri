import { useCallback, useEffect, useRef, useState } from "preact/hooks";
import type { Api, Conversation } from "../api";
import { t } from "../strings";
import { ConfirmDialog } from "./ConfirmDialog";
import { IconPencil, IconPlus, IconTrash, Mark } from "./Icons";

interface Props {
  api: Api;
  activeId: string | null;
  refreshKey: number;
  open: boolean;
  onSelect: (id: string | null) => void;
  onError: (error: unknown) => void;
}

const PAGE_SIZE = 30;

export function Sidebar({ api, activeId, refreshKey, open, onSelect, onError }: Props) {
  const [items, setItems] = useState<Conversation[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [renaming, setRenaming] = useState<string | null>(null);
  const [draftTitle, setDraftTitle] = useState("");
  const [deleting, setDeleting] = useState<Conversation | null>(null);
  const renameInput = useRef<HTMLInputElement>(null);
  // Submit, blur and Esc can all end a rename; only the first one counts.
  const renamingRef = useRef<string | null>(null);

  const load = useCallback(
    async (after: string | null) => {
      setLoading(true);
      try {
        const query = new URLSearchParams({ limit: String(PAGE_SIZE) });
        if (after !== null) query.set("cursor", after);
        const page = await api.json<{ conversations: Conversation[]; next_cursor: string | null }>(
          "GET",
          `/v1/conversations?${query.toString()}`,
        );
        setItems((previous) => (after === null ? page.conversations : [...previous, ...page.conversations]));
        setCursor(page.next_cursor);
      } catch (error) {
        onError(error);
      } finally {
        setLoading(false);
      }
    },
    [api, onError],
  );

  useEffect(() => {
    void load(null);
  }, [load, refreshKey]);

  useEffect(() => {
    if (renaming !== null) renameInput.current?.focus();
  }, [renaming]);

  const startRename = (item: Conversation) => {
    renamingRef.current = item.conversation_id;
    setRenaming(item.conversation_id);
    setDraftTitle(item.title ?? "");
  };

  const saveRename = async (id: string) => {
    if (renamingRef.current !== id) return;
    renamingRef.current = null;
    const title = draftTitle.trim();
    setRenaming(null);
    if (title === "") return;
    try {
      const updated = await api.json<Conversation>("PATCH", `/v1/conversations/${encodeURIComponent(id)}`, { title });
      setItems((list) => list.map((item) => (item.conversation_id === id ? { ...item, title: updated.title } : item)));
    } catch (error) {
      onError(error);
    }
  };

  const confirmDelete = async () => {
    const target = deleting;
    setDeleting(null);
    if (target === null) return;
    try {
      await api.request("DELETE", `/v1/conversations/${encodeURIComponent(target.conversation_id)}`);
      setItems((list) => list.filter((item) => item.conversation_id !== target.conversation_id));
      if (target.conversation_id === activeId) onSelect(null);
    } catch (error) {
      onError(error);
    }
  };

  return (
    <nav class={`sidebar${open ? " open" : ""}`} aria-label={t.conversations} id="sidebar">
      <div class="brand">
        <Mark />
        <div>
          <div class="brand-name">{t.appName}</div>
          <div class="brand-tagline">{t.tagline}</div>
        </div>
      </div>
      <button type="button" class="button new-chat" onClick={() => onSelect(null)}>
        <IconPlus /> {t.newChat}
      </button>
      <h2 class="sidebar-heading">{t.conversations}</h2>
      <ul class="conversation-list">
        {items.map((item) => {
          const id = item.conversation_id;
          const title = item.title ?? t.untitled;
          if (renaming === id) {
            return (
              <li key={id} class="conversation renaming">
                <form
                  onSubmit={(event) => {
                    event.preventDefault();
                    void saveRename(id);
                  }}
                >
                  <label class="visually-hidden" for={`rename-${id}`}>{t.renameLabel}</label>
                  <input
                    id={`rename-${id}`}
                    ref={renameInput}
                    class="rename-input"
                    value={draftTitle}
                    maxLength={200}
                    onInput={(event) => setDraftTitle(event.currentTarget.value)}
                    onKeyDown={(event) => {
                      if (event.key === "Escape") {
                        event.stopPropagation();
                        renamingRef.current = null;
                        setRenaming(null);
                      }
                    }}
                    onBlur={() => void saveRename(id)}
                  />
                </form>
              </li>
            );
          }
          return (
            <li key={id} class={`conversation${id === activeId ? " active" : ""}`}>
              <button
                type="button"
                class="conversation-open"
                aria-current={id === activeId ? "page" : undefined}
                onClick={() => onSelect(id)}
              >
                {title}
              </button>
              <span class="conversation-actions" role="group" aria-label={`${t.conversationActions}: ${title}`}>
                <button type="button" class="icon-button" aria-label={`${t.rename}: ${title}`} title={t.rename} onClick={() => startRename(item)}>
                  <IconPencil />
                </button>
                <button type="button" class="icon-button" aria-label={`${t.delete}: ${title}`} title={t.delete} onClick={() => setDeleting(item)}>
                  <IconTrash />
                </button>
              </span>
            </li>
          );
        })}
      </ul>
      {loading && <p class="sidebar-note">{t.loadingList}</p>}
      {!loading && items.length === 0 && <p class="sidebar-note">{t.emptyList}</p>}
      {!loading && cursor !== null && (
        <button type="button" class="button subtle" onClick={() => void load(cursor)}>
          {t.loadMore}
        </button>
      )}
      {deleting !== null && (
        <ConfirmDialog
          title={t.deleteTitle}
          body={`${deleting.title ?? t.untitled}: ${t.deleteBody}`}
          confirmLabel={t.delete}
          onConfirm={() => void confirmDelete()}
          onCancel={() => setDeleting(null)}
        />
      )}
    </nav>
  );
}
