import { Fragment } from "react";
import type { AskResponse } from "../api/types";
import { useI18n } from "../i18n/i18n";
import { SourceCard } from "./SourceCard";

/** Splits "text[1] more[2]" into text parts and citation numbers. */
export function splitCitations(text: string): (string | number)[] {
  return text.split(/\[(\d+)\]/).map((part, i) => (i % 2 === 1 ? Number(part) : part));
}

export function AnswerView({
  answer,
  onFollowup,
}: {
  answer: AskResponse;
  onFollowup: (question: string) => void;
}) {
  const { t } = useI18n();
  const known = new Set(answer.sources.map((s) => s.n));
  const covered = answer.status === "answered";

  return (
    <article aria-labelledby="answer-title" className="space-y-6">
      <section className="rounded-lg border border-stone-200 bg-white p-5">
        <h2 id="answer-title" className="mb-3 text-lg font-semibold">
          {covered ? t("answer") : t("notCovered")}
        </h2>
        <p lang={answer.lang} className="leading-relaxed whitespace-pre-line">
          {splitCitations(answer.answer).map((part, i) =>
            typeof part === "number" && known.has(part) ? (
              <sup key={i}>
                <a
                  href={`#source-${part}`}
                  className="mx-0.5 font-semibold text-teal-800 no-underline hover:underline"
                  aria-label={t("citationLabel", { n: part })}
                >
                  [{part}]
                </a>
              </sup>
            ) : (
              <Fragment key={i}>{typeof part === "number" ? `[${part}]` : part}</Fragment>
            ),
          )}
        </p>
        {covered && answer.citation_check === "done" && (
          <p className="mt-3 text-sm text-emerald-800">{t("checkDone")}</p>
        )}
        {answer.citation_check === "failed" && (
          <p className="mt-3 text-sm text-amber-800">{t("checkFailed")}</p>
        )}
        {answer.unsupported_claims > 0 && (
          <p className="mt-1 text-sm text-stone-600">
            {t("checkDropped", { n: answer.unsupported_claims })}
          </p>
        )}
      </section>

      {answer.warnings.length > 0 && (
        <div role="note" className="rounded-lg border border-amber-300 bg-amber-50 p-4 text-sm">
          <ul className="list-disc space-y-1 pl-5">
            {answer.warnings.map((w) => (
              <li key={w}>{w}</li>
            ))}
          </ul>
        </div>
      )}

      <section aria-labelledby="sources-title">
        <h2 id="sources-title" className="mb-3 text-lg font-semibold">
          {t("sources")}
        </h2>
        {answer.sources.length > 0 ? (
          <ol className="space-y-3">
            {answer.sources.map((s) => (
              <SourceCard key={s.n} source={s} />
            ))}
          </ol>
        ) : (
          <p className="text-sm text-stone-600">{t("noSources")}</p>
        )}
      </section>

      {answer.followups.length > 0 && (
        <section aria-labelledby="followups-title">
          <h2 id="followups-title" className="mb-2 text-base font-semibold">
            {t("followups")}
          </h2>
          <ul className="flex flex-wrap gap-2">
            {answer.followups.map((q) => (
              <li key={q}>
                <button
                  type="button"
                  onClick={() => onFollowup(q)}
                  className="rounded-full border border-teal-700 px-3 py-1 text-sm text-teal-800 hover:bg-teal-50"
                >
                  {q}
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}

      <p className="border-t border-stone-200 pt-4 text-sm text-stone-600">{answer.disclaimer}</p>
    </article>
  );
}
