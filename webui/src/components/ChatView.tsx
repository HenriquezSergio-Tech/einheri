import { useCallback, useEffect, useRef, useState } from "preact/hooks";
import type { Api, Conversation, ModelInfo, StoredMessage } from "../api";
import { t } from "../strings";
import { Turn, type TurnStatus } from "../turn";
import { IconSend, IconStop } from "./Icons";
import { Markdown } from "./Markdown";

interface DisplayMessage {
  key: string;
  role: "user" | "assistant";
  content: string;
  status: TurnStatus | "streaming";
  errorCode: string | null;
}

interface Props {
  api: Api;
  conversationId: string | null;
  disabled: boolean;
  models: ModelInfo[];
  onConversationCreated: (id: string) => void;
  onTurnFinished: () => void;
  onError: (error: unknown) => void;
}

let keySeq = 0;
const nextKey = () => `local-${++keySeq}`;

function toDisplay(message: StoredMessage): DisplayMessage | null {
  if (message.role !== "user" && message.role !== "assistant") return null;
  const status: TurnStatus =
    message.status === "cancelled" ? "cancelled" : message.status === "error" ? "error" : "complete";
  return { key: message.message_id, role: message.role, content: message.content, status, errorCode: message.error_code };
}

export function ChatView({ api, conversationId, disabled, models, onConversationCreated, onTurnFinished, onError }: Props) {
  const [messages, setMessages] = useState<DisplayMessage[]>([]);
  const [draft, setDraft] = useState("");
  const [model, setModel] = useState("");
  const [turn, setTurn] = useState<Turn | null>(null);
  const [announcement, setAnnouncement] = useState("");
  const composer = useRef<HTMLTextAreaElement>(null);
  const logEnd = useRef<HTMLDivElement>(null);
  const currentId = useRef<string | null>(conversationId);
  // Set when this view created the conversation itself, so the id change does not reload.
  const createdHere = useRef<string | null>(null);
  const pendingText = useRef<string | null>(null);
  const frame = useRef<number | null>(null);

  const streamingHere = turn !== null && turn.conversationId === conversationId;

  useEffect(() => {
    currentId.current = conversationId;
    if (conversationId === null) {
      setMessages([]);
      setModel("");
      composer.current?.focus();
      return;
    }
    if (createdHere.current === conversationId) {
      createdHere.current = null;
      return;
    }
    let stale = false;
    const id = encodeURIComponent(conversationId);
    Promise.all([
      api.json<Conversation>("GET", `/v1/conversations/${id}`),
      api.json<{ messages: StoredMessage[] }>("GET", `/v1/conversations/${id}/messages`),
    ])
      .then(([conversation, page]) => {
        if (stale) return;
        setModel(conversation.model_alias ?? "");
        setMessages(page.messages.map(toDisplay).filter((item): item is DisplayMessage => item !== null));
        composer.current?.focus();
      })
      .catch(onError);
    return () => {
      stale = true;
    };
  }, [api, conversationId, onError]);

  useEffect(() => {
    logEnd.current?.scrollIntoView({ block: "end" });
  }, [messages]);

  const showText = useCallback((text: string) => {
    // Re-render the streaming reply at most once per animation frame.
    pendingText.current = text;
    if (frame.current !== null) return;
    frame.current = requestAnimationFrame(() => {
      frame.current = null;
      const value = pendingText.current;
      if (value === null) return;
      setMessages((list) => {
        const last = list[list.length - 1];
        if (last === undefined || last.status !== "streaming") return list;
        return [...list.slice(0, -1), { ...last, content: value }];
      });
    });
  }, []);

  const stop = useCallback(() => {
    if (turn === null) return;
    void turn.stop();
    composer.current?.focus();
  }, [turn]);

  useEffect(() => {
    if (turn === null) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !event.defaultPrevented) stop();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [turn, stop]);

  const send = async () => {
    const content = draft.trim();
    if (content === "" || turn !== null || disabled) return;
    let id = conversationId;
    try {
      if (id === null) {
        const created = await api.json<Conversation>("POST", "/v1/conversations", model ? { model_alias: model } : {});
        id = created.conversation_id;
        createdHere.current = id;
        currentId.current = id;
        onConversationCreated(id);
      }
    } catch (error) {
      onError(error);
      return;
    }
    setDraft("");
    const assistantKey = nextKey();
    setMessages((list) => [
      ...list,
      { key: nextKey(), role: "user", content, status: "complete", errorCode: null },
      { key: assistantKey, role: "assistant", content: "", status: "streaming", errorCode: null },
    ]);
    const active = new Turn(api, id);
    setTurn(active);
    setAnnouncement(t.replying);
    const request = model ? { content, model } : { content };
    const result = await active.run(request, (text) => {
      if (currentId.current === active.conversationId) showText(text);
    });
    if (frame.current !== null) cancelAnimationFrame(frame.current);
    frame.current = null;
    pendingText.current = null;
    setTurn(null);
    if (currentId.current === active.conversationId) {
      setMessages((list) =>
        list.map((item) =>
          item.key === assistantKey
            ? { ...item, content: result.content, status: result.status, errorCode: result.error?.code ?? null }
            : item,
        ),
      );
      setAnnouncement(result.status === "cancelled" ? t.replyStopped : result.status === "error" ? t.failedNote : t.replyDone);
      composer.current?.focus();
    }
    if (result.error !== null && result.status === "error") onError(result.error);
    onTurnFinished();
  };

  const changeModel = async (value: string) => {
    setModel(value);
    if (conversationId === null) return;
    try {
      await api.json("PATCH", `/v1/conversations/${encodeURIComponent(conversationId)}`, value ? { model_alias: value } : { clear_model_alias: true });
    } catch (error) {
      onError(error);
    }
  };

  const localModels = models.filter((item) => item.provider === "ollama" && item.enabled !== false);

  return (
    <section class="chat" aria-label={t.appName}>
      <div class="chat-toolbar">
        <label class="model-picker">
          <span>{t.model}</span>
          <select value={model} disabled={disabled} onChange={(event) => void changeModel(event.currentTarget.value)}>
            <option value="">{t.modelAuto}</option>
            {localModels.map((item) => (
              <option key={item.alias} value={item.alias}>
                {item.alias} · {item.model}
                {item.available ? "" : ` (${t.modelUnavailable})`}
              </option>
            ))}
          </select>
        </label>
      </div>
      <div class="log" role="log" aria-busy={streamingHere ? "true" : "false"} aria-label={t.conversations}>
        {messages.length === 0 && (
          <div class="empty">
            <h1>{t.emptyChatTitle}</h1>
            {!disabled && <p>{t.emptyChatBody}</p>}
          </div>
        )}
        {messages.map((message) => (
          <article key={message.key} class={`message ${message.role} ${message.status}`}>
            <h2 class="visually-hidden">{message.role === "user" ? t.you : t.assistant}</h2>
            {message.role === "user" ? (
              <p class="user-text">{message.content}</p>
            ) : (
              <Markdown text={message.content} final={message.status !== "streaming"} />
            )}
            {message.status === "streaming" && message.content === "" && <span class="typing" aria-hidden="true" />}
            {message.status === "cancelled" && <p class="note">{t.cancelledNote}</p>}
            {message.status === "error" && (
              <p class="note error">
                {t.failedNote}
                {message.errorCode ? ` (${message.errorCode})` : ""}
              </p>
            )}
          </article>
        ))}
        <div ref={logEnd} />
      </div>
      <div class="visually-hidden" role="status" aria-live="polite">{announcement}</div>
      <form
        class="composer"
        onSubmit={(event) => {
          event.preventDefault();
          void send();
        }}
      >
        <label class="visually-hidden" for="composer">{t.composerLabel}</label>
        <textarea
          id="composer"
          ref={composer}
          rows={1}
          value={draft}
          disabled={disabled}
          placeholder={t.composerPlaceholder}
          onInput={(event) => {
            const area = event.currentTarget;
            setDraft(area.value);
            area.style.height = "auto";
            area.style.height = `${Math.min(area.scrollHeight, 240)}px`;
          }}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
              event.preventDefault();
              void send();
            }
          }}
        />
        {streamingHere ? (
          <button type="button" class="button primary" onClick={stop} title={t.stopHint}>
            <IconStop /> {t.stop}
          </button>
        ) : (
          <button type="submit" class="button primary" disabled={disabled || turn !== null || draft.trim() === ""}>
            <IconSend /> {t.send}
          </button>
        )}
      </form>
    </section>
  );
}
