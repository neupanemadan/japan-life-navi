import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ANSWER, sseResponse } from "../test/fixtures";
import { renderWith } from "../test/render";
import { AskPage } from "./AskPage";

const auth = {
  isLoading: false,
  isAuthenticated: true,
  error: undefined as Error | undefined,
  user: { access_token: "t0k", profile: { sub: "alice", preferred_username: "alice" } },
  signinRedirect: vi.fn(),
  signoutRedirect: vi.fn(),
};

vi.mock("react-oidc-context", () => ({ useAuth: () => auth }));

beforeEach(() => {
  auth.isLoading = false;
  auth.isAuthenticated = true;
  auth.error = undefined;
  auth.signinRedirect.mockReset();
});
afterEach(() => vi.unstubAllGlobals());

async function ask(question: string) {
  await userEvent.type(screen.getByLabelText("Your question"), question);
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
}

describe("AskPage", () => {
  it("asks, shows progress, then the cited answer", async () => {
    let release: (r: Response) => void = () => {};
    vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>((r) => (release = r))));
    renderWith(<AskPage />);
    expect(screen.getByText(/Your answer will appear here/)).toBeInTheDocument();

    await ask("When must I notify Immigration?");
    expect(screen.getByRole("status")).toHaveTextContent("Searching official pages");
    expect(screen.getByRole("button", { name: "Working…" })).toBeDisabled();

    release(
      sseResponse([
        ["stage", { stage: "writing", passages: 6 }],
        ["stage", { stage: "checking", claims: 2 }],
        ["answer", ANSWER],
      ]),
    );
    expect(await screen.findByRole("heading", { name: "Answer" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Source 1" })).toBeInTheDocument();
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("sends the question in the UI language", async () => {
    const fetchMock = vi.fn().mockResolvedValue(sseResponse([["answer", ANSWER]]));
    vi.stubGlobal("fetch", fetchMock);
    renderWith(<AskPage />, "ja");
    await userEvent.type(screen.getByLabelText("質問"), "届出の期限は？");
    await userEvent.click(screen.getByRole("button", { name: "質問する" }));
    await screen.findByRole("heading", { name: "回答" });
    const init = fetchMock.mock.calls[0]![1] as RequestInit;
    expect(JSON.parse(init.body as string)).toEqual({ question: "届出の期限は？", lang: "ja" });
  });

  it("shows a readable error and retries", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(sseResponse([["error", { title: "Answer service unavailable", status: 503 }]]))
      .mockResolvedValueOnce(sseResponse([["answer", ANSWER]]));
    vi.stubGlobal("fetch", fetchMock);
    renderWith(<AskPage />);
    await ask("pension");
    expect(await screen.findByRole("alert")).toHaveTextContent("The answer service is unavailable");
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("heading", { name: "Answer" })).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("asks to sign in again when the token expired", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(new Response(JSON.stringify({ title: "Unauthorized", status: 401 }), { status: 401 })),
    );
    renderWith(<AskPage />);
    await ask("pension");
    expect(await screen.findByRole("alert")).toHaveTextContent("Your sign-in expired");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(auth.signinRedirect).toHaveBeenCalled();
  });

  it("does not send empty or too long questions", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    renderWith(<AskPage />);
    expect(screen.getByRole("button", { name: "Ask" })).toBeDisabled();
    const box = screen.getByLabelText("Your question");
    await userEvent.click(box);
    await userEvent.paste("x".repeat(501));
    expect(box).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByText("Please keep the question under 500 characters.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Ask" })).toBeDisabled();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("asks to sign in first", async () => {
    auth.isAuthenticated = false;
    renderWith(<AskPage />);
    expect(screen.queryByLabelText("Your question")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(auth.signinRedirect).toHaveBeenCalled();
  });
});
