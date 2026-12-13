// One assistant turn: post the message, read the SSE stream, and support stop.
// Stop asks the server to cancel (POST /cancel) and keeps reading until the server's
// terminal event, so the stored partial reply and its "cancelled" status are shown.
import { ApiError, type Api, type StoredMessage } from "./api";
import { readEvents } from "./sse";

export type TurnStatus = "complete" | "cancelled" | "error";

export interface TurnResult {
  status: TurnStatus;
  content: string;
  message: StoredMessage | null;
  error: ApiError | null;
}

export interface TurnRequest {
  content: string;
  model?: string;
}

const TERMINAL: Record<string, TurnStatus> = {
  "conversation.turn.completed": "complete",
  "conversation.turn.cancelled": "cancelled",
  "conversation.turn.failed": "error",
};

/** If the server does not finish within this time after stop, drop the connection. */
export const STOP_GRACE_MS = 10_000;

export class Turn {
  private readonly controller = new AbortController();
  private stopping = false;
  private finished = false;
  private stopTimer: ReturnType<typeof setTimeout> | undefined;

  constructor(
    private readonly api: Api,
    readonly conversationId: string,
  ) {}

  get isStopping(): boolean {
    return this.stopping;
  }

  async run(request: TurnRequest, onText: (text: string) => void): Promise<TurnResult> {
    let content = "";
    let status: TurnStatus | null = null;
    let message: StoredMessage | null = null;
    let error: ApiError | null = null;
    const path = `/v1/conversations/${encodeURIComponent(this.conversationId)}/messages`;
    try {
      const response = await this.api.request("POST", path, request, this.controller.signal);
      if (response.body === null) throw new ApiError("Empty response", response.status, "EMPTY_STREAM");
      for await (const event of readEvents(response.body)) {
        const payload = parse(event.data);
        const name = typeof payload["event"] === "string" ? payload["event"] : event.event;
        if (name === "response.delta" && typeof payload["delta"] === "string") {
          content += payload["delta"];
          onText(content);
        } else if (name === "response.error") {
          const detail = (payload["error"] ?? {}) as { code?: string; message?: string };
          error = new ApiError(detail.message ?? "Reply failed", 200, detail.code ?? "INFERENCE_FAILED");
        } else if (name in TERMINAL) {
          status = TERMINAL[name] ?? "error";
          message = (payload["message"] as StoredMessage | null) ?? null;
        }
      }
    } catch (caught) {
      if (caught instanceof ApiError) error = caught;
      else if (!(caught instanceof DOMException && caught.name === "AbortError")) {
        error = new ApiError(String(caught), 0, "NETWORK_ERROR");
      }
    } finally {
      this.finished = true;
      clearTimeout(this.stopTimer);
    }
    if (status === null) status = this.stopping && error === null ? "cancelled" : "error";
    if (message !== null && typeof message.content === "string" && message.content.length >= content.length) {
      content = message.content;
    }
    return { status, content, message, error };
  }

  /** Ask the server to stop this turn. Safe to call more than once. */
  async stop(): Promise<void> {
    if (this.stopping || this.finished) return;
    this.stopping = true;
    // Backstop: a dropped connection also cancels the turn server-side.
    this.stopTimer = setTimeout(() => this.controller.abort(), STOP_GRACE_MS);
    try {
      await this.api.request(
        "POST",
        `/v1/conversations/${encodeURIComponent(this.conversationId)}/cancel`,
      );
    } catch {
      this.controller.abort();
    }
  }
}

function parse(data: string): Record<string, unknown> {
  try {
    const value: unknown = JSON.parse(data);
    return typeof value === "object" && value !== null ? (value as Record<string, unknown>) : {};
  } catch {
    return {};
  }
}
