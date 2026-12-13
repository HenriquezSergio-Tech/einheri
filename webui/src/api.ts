// Same-origin client for the native API. The session cookie travels automatically
// (HttpOnly, never visible here); the CSRF token is held in memory only.

export interface SessionInfo {
  authenticated: boolean;
  csrf_token: string;
  conversations_enabled: boolean;
  version: string;
}

export interface Conversation {
  conversation_id: string;
  title: string | null;
  model_alias: string | null;
  updated_at: string;
  busy?: boolean;
}

export interface StoredMessage {
  message_id: string;
  role: "user" | "assistant" | "system";
  content: string;
  status: string;
  model_alias: string | null;
  request_id: string | null;
  error_code: string | null;
}

export interface ModelInfo {
  alias: string;
  provider: string;
  model: string;
  available: boolean;
  enabled?: boolean;
}

export type ErrorKind = "session" | "conversations_disabled" | "rejected" | "network" | "other";

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly code: string,
    readonly check: string | null = null,
    readonly requestId: string | null = null,
  ) {
    super(message);
    this.name = "ApiError";
  }

  get kind(): ErrorKind {
    if (this.status === 0) return "network";
    if (this.code === "WEBUI_UNAUTHORIZED") return "session";
    if (this.code === "CONVERSATIONS_DISABLED") return "conversations_disabled";
    if (this.code === "REQUEST_BOUNDARY_REJECTED") {
      return this.check === "session" || this.check === "csrf" || this.check === "origin"
        ? "session"
        : "rejected";
    }
    return "other";
  }
}

const STATE_CHANGING = new Set(["POST", "PUT", "PATCH", "DELETE"]);

export type FetchLike = (input: string, init: RequestInit) => Promise<Response>;

export class Api {
  private csrf = "";

  constructor(private readonly fetchImpl: FetchLike = (input, init) => fetch(input, init)) {}

  async session(): Promise<SessionInfo> {
    const info = await this.json<SessionInfo>("GET", "/ui/api/session");
    this.csrf = info.csrf_token;
    return info;
  }

  /** Test seam: lets unit tests start from a known CSRF token. */
  setCsrfToken(token: string): void {
    this.csrf = token;
  }

  async request(
    method: string,
    path: string,
    body?: unknown,
    signal?: AbortSignal,
  ): Promise<Response> {
    const headers: Record<string, string> = { accept: "application/json" };
    if (STATE_CHANGING.has(method)) headers["x-einheri-csrf"] = this.csrf;
    const init: RequestInit = { method, headers, credentials: "same-origin", cache: "no-store" };
    if (body !== undefined) {
      headers["content-type"] = "application/json";
      init.body = JSON.stringify(body);
    }
    if (signal !== undefined) init.signal = signal;
    let response: Response;
    try {
      response = await this.fetchImpl(path, init);
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") throw error;
      throw new ApiError(String(error), 0, "NETWORK_ERROR");
    }
    if (!response.ok) throw await toApiError(response);
    return response;
  }

  async json<T>(method: string, path: string, body?: unknown): Promise<T> {
    const response = await this.request(method, path, body);
    return (await response.json()) as T;
  }
}

async function toApiError(response: Response): Promise<ApiError> {
  try {
    const payload = (await response.json()) as {
      error?: { code?: string; message?: string; request_id?: string; details?: { check?: string } };
    };
    const error = payload.error ?? {};
    return new ApiError(
      error.message ?? response.statusText,
      response.status,
      error.code ?? `HTTP_${response.status}`,
      error.details?.check ?? null,
      error.request_id ?? null,
    );
  } catch {
    return new ApiError(response.statusText, response.status, `HTTP_${response.status}`);
  }
}
