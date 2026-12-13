// Server-sent events over fetch. EventSource cannot POST, so the chat stream is read from
// a fetch Response body and parsed here, following the WHATWG event-stream rules.

export interface SseEvent {
  event: string;
  data: string;
}

export class SseParser {
  private buffer = "";
  private data: string[] = [];
  private eventName = "";

  constructor(private readonly onEvent: (event: SseEvent) => void) {}

  /** Feed decoded text. Chunks may split lines, fields or CRLF pairs anywhere. */
  push(text: string): void {
    this.buffer += text;
    for (;;) {
      const match = /\r\n|\r|\n/.exec(this.buffer);
      if (match === null) return;
      // A trailing lone CR may be the first half of a CRLF split across chunks.
      if (match[0] === "\r" && match.index === this.buffer.length - 1) return;
      const line = this.buffer.slice(0, match.index);
      this.buffer = this.buffer.slice(match.index + match[0].length);
      this.line(line);
    }
  }

  /** End of stream: an unterminated event is discarded, as the spec requires. */
  end(): void {
    // A final lone CR was held back as a possible CRLF half; at the end it is a line end.
    if (this.buffer.endsWith("\r")) {
      const line = this.buffer.slice(0, -1);
      this.buffer = "";
      this.line(line);
    }
    this.buffer = "";
    this.data = [];
    this.eventName = "";
  }

  private line(line: string): void {
    if (line === "") {
      if (this.data.length > 0) {
        this.onEvent({ event: this.eventName || "message", data: this.data.join("\n") });
      }
      this.data = [];
      this.eventName = "";
      return;
    }
    if (line.startsWith(":")) return;
    const colon = line.indexOf(":");
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? "" : line.slice(colon + 1);
    if (value.startsWith(" ")) value = value.slice(1);
    if (field === "data") this.data.push(value);
    else if (field === "event") this.eventName = value;
  }
}

/** Yield events from a streaming response body, decoding UTF-8 across chunk borders. */
export async function* readEvents(body: ReadableStream<Uint8Array>): AsyncGenerator<SseEvent> {
  const reader = body.getReader();
  const decoder = new TextDecoder("utf-8");
  const queue: SseEvent[] = [];
  const parser = new SseParser((event) => queue.push(event));
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) {
        parser.push(decoder.decode());
        parser.end();
        break;
      }
      parser.push(decoder.decode(value, { stream: true }));
      while (queue.length > 0) yield queue.shift() as SseEvent;
    }
    while (queue.length > 0) yield queue.shift() as SseEvent;
  } finally {
    reader.releaseLock();
  }
}
