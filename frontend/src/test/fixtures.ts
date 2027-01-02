import type { AskResponse } from "../api/types";

export const ANSWER: AskResponse = {
  status: "answered",
  lang: "en",
  answer: "Notify Immigration within 14 days.[1] You can do it online.[2]",
  claims: [
    { text: "Notify Immigration within 14 days.", chunk_ids: [11], sources: [1], supported: true },
    { text: "You can do it online.", chunk_ids: [12], sources: [2], supported: true },
  ],
  sources: [
    {
      n: 1,
      document_id: 7,
      title: "Notification of contracting organisation",
      url: "https://www.isa.go.jp/en/procedures/notice.html",
      agency: "Immigration Services Agency",
      topic: "residence",
      pages: [],
      page_updated_at: "2026-11-01",
      last_checked_at: "2026-12-30T01:00:00Z",
      status: "fresh",
      changed: false,
    },
    {
      n: 2,
      document_id: 8,
      title: null,
      url: "https://www.isa.go.jp/en/online.pdf",
      agency: "Immigration Services Agency",
      topic: "residence",
      pages: [3, 4],
      page_updated_at: null,
      last_checked_at: null,
      status: "unverified",
      changed: true,
    },
  ],
  followups: ["What documents do I need?"],
  freshness: "unverified",
  disclaimer: "General information only. Confirm with the office.",
  warnings: ["One source could not be re-checked."],
  citation_check: "done",
  unsupported_claims: 1,
};

/** A fetch Response whose body is the given Server-Sent Events, sent in small chunks. */
export function sseResponse(events: [string, unknown][], chunk = 7): Response {
  const text = events.map(([e, d]) => `event: ${e}\ndata: ${JSON.stringify(d)}\n\n`).join("");
  const bytes = new TextEncoder().encode(text);
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (let i = 0; i < bytes.length; i += chunk) controller.enqueue(bytes.slice(i, i + chunk));
      controller.close();
    },
  });
  return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
}
