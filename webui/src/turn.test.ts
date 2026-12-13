import { describe, expect, it, vi } from "vitest";
import { Api } from "./api";
import { Turn } from "./turn";

const encoder = new TextEncoder();

function sse(payload: Record<string, unknown>): Uint8Array {
  return encoder.encode(`event: ${String(payload["event"])}\ndata: ${JSON.stringify(payload)}\n\n`);
}

/** A fake server: one streaming POST /messages and a POST /cancel that ends the stream. */
function fakeServer(options: { cancelFails?: boolean } = {}) {
  let stream!: ReadableStreamDefaultController<Uint8Array>;
  const calls: { method: string; url: string; init: RequestInit }[] = [];
  const fetchImpl = vi.fn(async (url: string, init: RequestInit) => {
    calls.push({ method: String(init.method), url, init });
    if (url.endsWith("/messages")) {
      const body = new ReadableStream<Uint8Array>({
        start(controller) {
          stream = controller;
          controller.enqueue(sse({ event: "conversation.turn.started", conversation_id: "c1" }));
          controller.enqueue(sse({ event: "response.delta", delta: "Partial " }));
          controller.enqueue(sse({ event: "response.delta", delta: "answer" }));
        },
      });
      init.signal?.addEventListener("abort", () => stream.error(new DOMException("aborted", "AbortError")));
      return new Response(body, { status: 200, headers: { "content-type": "text/event-stream" } });
    }
    if (url.endsWith("/cancel")) {
      if (options.cancelFails) throw new TypeError("network down");
      queueMicrotask(() => {
        stream.enqueue(
          sse({
            event: "conversation.turn.cancelled",
            message: { message_id: "m2", role: "assistant", content: "Partial answer", status: "cancelled" },
          }),
        );
        stream.close();
      });
      return new Response(JSON.stringify({ conversation_id: "c1", cancelled: true }), { status: 200 });
    }
    return new Response("{}", { status: 404 });
  });
  return { fetchImpl, calls };
}

async function until(check: () => boolean): Promise<void> {
  for (let i = 0; i < 100 && !check(); i++) await new Promise((resolve) => setTimeout(resolve, 1));
}

describe("Turn stop flow", () => {
  it("cancels on the server and shows the partial reply as cancelled", async () => {
    const server = fakeServer();
    const api = new Api(server.fetchImpl);
    api.setCsrfToken("csrf-123");
    const turn = new Turn(api, "c1");
    const seen: string[] = [];
    const running = turn.run({ content: "hi" }, (text) => seen.push(text));
    await until(() => seen.includes("Partial answer"));

    await turn.stop();
    const result = await running;

    expect(result.status).toBe("cancelled");
    expect(result.content).toBe("Partial answer");
    expect(result.error).toBeNull();
    const cancel = server.calls.find((call) => call.url === "/v1/conversations/c1/cancel");
    expect(cancel?.method).toBe("POST");
    expect(cancel?.init.body).toBeUndefined();
    expect((cancel?.init.headers as Record<string, string>)["x-einheri-csrf"]).toBe("csrf-123");
    const post = server.calls.find((call) => call.url.endsWith("/messages"));
    expect((post?.init.headers as Record<string, string>)["content-type"]).toBe("application/json");
  });

  it("drops the connection when the cancel request fails, and still reports cancelled", async () => {
    const server = fakeServer({ cancelFails: true });
    const api = new Api(server.fetchImpl);
    const turn = new Turn(api, "c1");
    const seen: string[] = [];
    const running = turn.run({ content: "hi" }, (text) => seen.push(text));
    await until(() => seen.length === 2);

    await turn.stop();
    const result = await running;

    expect(result.status).toBe("cancelled");
    expect(result.content).toBe("Partial answer");
  });

  it("ignores stop after the turn finished", async () => {
    const server = fakeServer();
    const api = new Api(server.fetchImpl);
    const turn = new Turn(api, "c1");
    const running = turn.run({ content: "hi" }, () => undefined);
    await until(() => server.calls.length === 1);
    await turn.stop();
    await running;
    const cancels = server.calls.filter((call) => call.url.endsWith("/cancel")).length;
    await turn.stop();
    expect(server.calls.filter((call) => call.url.endsWith("/cancel")).length).toBe(cancels);
  });
});
