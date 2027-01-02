import { afterEach, describe, expect, it, vi } from "vitest";
import { ANSWER, sseResponse } from "../test/fixtures";
import { ApiError, askStream } from "./client";
import type { Stage } from "./types";

afterEach(() => vi.unstubAllGlobals());

describe("askStream", () => {
  it("sends the token, reports stages and returns the answer", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      sseResponse([
        ["stage", { stage: "searching" }],
        ["stage", { stage: "writing", passages: 6 }],
        ["answer", ANSWER],
      ]),
    );
    vi.stubGlobal("fetch", fetchMock);
    const stages: Stage[] = [];
    const answer = await askStream({ question: "q", lang: "en", token: "t0k", onStage: (s) => stages.push(s) });

    expect(answer.answer).toBe(ANSWER.answer);
    expect(stages).toEqual([{ stage: "searching" }, { stage: "writing", passages: 6 }]);
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/ask/stream");
    expect((init.headers as Record<string, string>).Authorization).toBe("Bearer t0k");
    expect(JSON.parse(init.body as string)).toEqual({ question: "q", lang: "en" });
  });

  it("turns an error event into an ApiError", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        sseResponse([["error", { title: "Answer service unavailable", status: 503 }]]),
      ),
    );
    await expect(askStream({ question: "q", token: "t" })).rejects.toMatchObject({ status: 503 });
  });

  it("reads a problem+json refusal", async () => {
    const problem = { title: "Daily question limit reached", status: 429, detail: "Try again in 60 seconds." };
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify(problem), { status: 429, headers: { "Content-Type": "application/problem+json" } }),
      ),
    );
    const err = await askStream({ question: "q", token: "t" }).catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err).toMatchObject({ status: 429, title: "Daily question limit reached" });
  });

  it("reports a network failure as status 0, and a stream that ends early", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    await expect(askStream({ question: "q", token: "t" })).rejects.toMatchObject({ status: 0 });
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(sseResponse([["stage", { stage: "searching" }]])));
    await expect(askStream({ question: "q", token: "t" })).rejects.toMatchObject({ status: 0 });
  });
});
