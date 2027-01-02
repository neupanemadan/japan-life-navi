import { readEvents } from "./sse";
import type { AskResponse, Lang, Problem, Stage } from "./types";

/** An error the page can show: the API's problem, or a network failure (status 0). */
export class ApiError extends Error {
  readonly status: number;
  readonly title: string;

  constructor(problem: Problem) {
    super(problem.detail ?? problem.title);
    this.status = problem.status;
    this.title = problem.title;
  }
}

async function problemOf(response: Response): Promise<ApiError> {
  try {
    const body = (await response.json()) as Partial<Problem>;
    return new ApiError({
      status: response.status,
      title: body.title ?? response.statusText,
      detail: body.detail,
    });
  } catch {
    return new ApiError({ status: response.status, title: response.statusText });
  }
}

export interface AskArgs {
  question: string;
  lang?: Lang;
  token: string;
  onStage?: (stage: Stage) => void;
  signal?: AbortSignal;
}

/** `POST /api/ask/stream`: reports each stage, resolves with the checked answer. */
export async function askStream({
  question,
  lang,
  token,
  onStage,
  signal,
}: AskArgs): Promise<AskResponse> {
  let response: Response;
  try {
    response = await fetch("/api/ask/stream", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "text/event-stream",
        Authorization: `Bearer ${token}`,
      },
      body: JSON.stringify(lang ? { question, lang } : { question }),
      signal,
    });
  } catch (err) {
    if (signal?.aborted) throw err;
    throw new ApiError({ status: 0, title: "Network error" });
  }
  if (!response.ok || !response.body) throw await problemOf(response);
  for await (const e of readEvents(response.body)) {
    if (e.event === "stage") onStage?.(JSON.parse(e.data) as Stage);
    else if (e.event === "answer") return JSON.parse(e.data) as AskResponse;
    else if (e.event === "error") throw new ApiError(JSON.parse(e.data) as Problem);
  }
  throw new ApiError({ status: 0, title: "The answer stream ended early" });
}
