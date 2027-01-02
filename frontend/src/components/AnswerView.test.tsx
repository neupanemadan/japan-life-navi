import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ANSWER } from "../test/fixtures";
import { renderWith } from "../test/render";
import { AnswerView, splitCitations } from "./AnswerView";

describe("splitCitations", () => {
  it("separates citation numbers from text", () => {
    expect(splitCitations("A.[1] B.[2][3]")).toEqual(["A.", 1, " B.", 2, "", 3, ""]);
  });
});

describe("AnswerView", () => {
  it("links each citation to its source card, with dates and status", () => {
    renderWith(<AnswerView answer={ANSWER} onFollowup={() => {}} />);
    expect(screen.getByRole("heading", { name: "Answer" })).toBeInTheDocument();
    const cite = screen.getByRole("link", { name: "Source 1" });
    expect(cite).toHaveAttribute("href", "#source-1");

    const cards = screen.getAllByRole("listitem").filter((li) => li.id.startsWith("source-"));
    expect(cards).toHaveLength(2);
    const first = within(cards[0]!);
    const link = first.getByRole("link", { name: "Notification of contracting organisation" });
    expect(link).toHaveAttribute("href", ANSWER.sources[0]!.url);
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
    expect(first.getByText(/Page updated 1 Nov 2026/)).toBeInTheDocument();
    expect(first.getByText("Checked recently")).toBeInTheDocument();

    const second = within(cards[1]!);
    expect(second.getByRole("link", { name: ANSWER.sources[1]!.url })).toBeInTheDocument();
    expect(second.getByText(/p\. 3, 4/)).toBeInTheDocument();
    expect(second.getByText("Update date not stated on the page")).toBeInTheDocument();
    expect(second.getByText("Could not re-check")).toBeInTheDocument();
    expect(second.getByText("Page changed")).toBeInTheDocument();
  });

  it("shows the check result, warnings and disclaimer", () => {
    renderWith(<AnswerView answer={ANSWER} onFollowup={() => {}} />);
    expect(screen.getByText("Every claim was checked against its source.")).toBeInTheDocument();
    expect(screen.getByText(/1 claim\(s\) were removed/)).toBeInTheDocument();
    expect(screen.getByRole("note")).toHaveTextContent("One source could not be re-checked.");
    expect(screen.getByText(ANSWER.disclaimer)).toBeInTheDocument();
  });

  it("asks a follow-up question", async () => {
    const onFollowup = vi.fn();
    renderWith(<AnswerView answer={ANSWER} onFollowup={onFollowup} />);
    await userEvent.click(screen.getByRole("button", { name: "What documents do I need?" }));
    expect(onFollowup).toHaveBeenCalledWith("What documents do I need?");
  });

  it("says when the official pages do not cover the question, in Japanese", () => {
    renderWith(
      <AnswerView
        answer={{ ...ANSWER, status: "not_covered", answer: "記載がありません。", sources: [], followups: [] }}
        onFollowup={() => {}}
      />,
      "ja",
    );
    expect(screen.getByRole("heading", { name: "手元の公式ページには記載がありません" })).toBeInTheDocument();
    expect(screen.getByText("出典はありません。")).toBeInTheDocument();
  });
});
