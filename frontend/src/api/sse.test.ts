import { describe, expect, it } from "vitest";
import { parseBlock, readEvents } from "./sse";

function stream(...chunks: string[]): ReadableStream<Uint8Array> {
  const enc = new TextEncoder();
  return new ReadableStream({
    start(c) {
      chunks.forEach((x) => c.enqueue(enc.encode(x)));
      c.close();
    },
  });
}

async function all(body: ReadableStream<Uint8Array>) {
  const out = [];
  for await (const e of readEvents(body)) out.push(e);
  return out;
}

describe("readEvents", () => {
  it("joins events split across chunks", async () => {
    const events = await all(stream('event: stage\ndata: {"st', 'age":"searching"}\n', "\nevent: answer\ndata: {}\n\n"));
    expect(events).toEqual([
      { event: "stage", data: '{"stage":"searching"}' },
      { event: "answer", data: "{}" },
    ]);
  });

  it("handles CRLF, comments and a last event without a blank line", async () => {
    const events = await all(stream(": keep-alive\r\n\r\nevent: a\r\ndata: 1\r\n\r\nevent: b\ndata: 2"));
    expect(events.map((e) => e.event)).toEqual(["a", "b"]);
  });

  it("keeps Japanese text split inside a character", async () => {
    const bytes = new TextEncoder().encode('event: answer\ndata: {"t":"届出"}\n\n');
    const body = new ReadableStream<Uint8Array>({
      start(c) {
        c.enqueue(bytes.slice(0, 26));
        c.enqueue(bytes.slice(26));
        c.close();
      },
    });
    const [event] = await all(body);
    expect(JSON.parse(event!.data)).toEqual({ t: "届出" });
  });
});

describe("parseBlock", () => {
  it("joins multi-line data and defaults the event name", () => {
    expect(parseBlock("data: a\ndata: b")).toEqual({ event: "message", data: "a\nb" });
    expect(parseBlock(": only a comment")).toBeNull();
  });
});
