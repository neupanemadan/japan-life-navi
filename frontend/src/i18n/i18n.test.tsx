import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { I18nProvider, useI18n } from "./i18n";
import { messages } from "./messages";

function Probe() {
  const { t, lang, setLang, formatDate } = useI18n();
  return (
    <div>
      <p>{t("stageWriting", { n: 6 })}</p>
      <p>{formatDate("2027-01-31")}</p>
      <button type="button" onClick={() => setLang(lang === "en" ? "ja" : "en")}>
        switch
      </button>
    </div>
  );
}

describe("i18n", () => {
  it("has the same keys in both languages, none empty", () => {
    expect(Object.keys(messages.ja).sort()).toEqual(Object.keys(messages.en).sort());
    for (const dict of Object.values(messages)) {
      for (const text of Object.values(dict)) expect(text.trim()).not.toBe("");
    }
  });

  it("fills values, formats dates in Tokyo time, and remembers the language", async () => {
    render(
      <I18nProvider>
        <Probe />
      </I18nProvider>,
    );
    expect(screen.getByText("Writing an answer from 6 passages…")).toBeInTheDocument();
    expect(screen.getByText("31 Jan 2027")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "switch" }));
    expect(screen.getByText("6件の抜粋から回答を作成しています…")).toBeInTheDocument();
    expect(screen.getByText("2027年1月31日")).toBeInTheDocument();
    expect(document.documentElement.lang).toBe("ja");
    expect(localStorage.getItem("jln.lang")).toBe("ja");
  });
});
