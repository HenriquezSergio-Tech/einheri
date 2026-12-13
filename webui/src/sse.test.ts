import { describe, expect, it } from "vitest";
import { readEvents, SseParser, type SseEvent } from "./sse";

function parseAll(chunks: string[]): SseEvent[] {
  const events: SseEvent[] = [];
  const parser = new SseParser((event) => events.push(event));
  for (const chunk of chunks) parser.push(chunk);
  parser.end();
  return events;
}

const STREAM =
  'event: response.delta\ndata: {"delta":"Hel"}\n\n' +
  ': keep-alive comment\n\n' +
  'data: {"delta":"lo"}\n\n' +
  'event: conversation.turn.completed\ndata: {"a":1,\ndata: "b":2}\n\n';

const EXPECTED: SseEvent[] = [
  { event: "response.delta", data: '{"delta":"Hel"}' },
  { event: "message", data: '{"delta":"lo"}' },
  { event: "conversation.turn.completed", data: '{"a":1,\n"b":2}' },
];

describe("SseParser", () => {
  it("parses a whole stream", () => {
    expect(parseAll([STREAM])).toEqual(EXPECTED);
  });

  it("handles a chunk boundary at every position", () => {
    for (let cut = 1; cut < STREAM.length; cut++) {
      expect(parseAll([STREAM.slice(0, cut), STREAM.slice(cut)])).toEqual(EXPECTED);
    }
  });

  it("handles one character per chunk", () => {
    expect(parseAll([...STREAM])).toEqual(EXPECTED);
  });

  it("joins multi-line data with newlines", () => {
    expect(parseAll(["data: one\ndata: two\ndata:three\n\n"])).toEqual([
      { event: "message", data: "one\ntwo\nthree" },
    ]);
  });

  it("accepts CRLF and CR line endings, including CRLF split across chunks", () => {
    const crlf = STREAM.replaceAll("\n", "\r\n");
    for (let cut = 1; cut < crlf.length; cut++) {
      expect(parseAll([crlf.slice(0, cut), crlf.slice(cut)])).toEqual(EXPECTED);
    }
    expect(parseAll([STREAM.replaceAll("\n", "\r")])).toEqual(EXPECTED);
  });

  it("drops an event that is not terminated by a blank line", () => {
    expect(parseAll(['data: {"delta":"x"}\n'])).toEqual([]);
  });

  it("ignores comments and unknown fields", () => {
    expect(parseAll([": hi\nid: 7\nretry: 10\ndata: ok\n\n"])).toEqual([{ event: "message", data: "ok" }]);
  });
});

describe("readEvents", () => {
  it("decodes UTF-8 split across byte chunks", async () => {
    const bytes = new TextEncoder().encode('data: {"delta":"héllo ✓ 🎉"}\n\n');
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        for (const byte of bytes) controller.enqueue(new Uint8Array([byte]));
        controller.close();
      },
    });
    const events: SseEvent[] = [];
    for await (const event of readEvents(body)) events.push(event);
    expect(events).toEqual([{ event: "message", data: '{"delta":"héllo ✓ 🎉"}' }]);
  });
});
