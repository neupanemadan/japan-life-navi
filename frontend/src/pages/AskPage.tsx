import { useMutation } from "@tanstack/react-query";
import { useRef, useState } from "react";
import type { FormEvent } from "react";
import { useAuth } from "react-oidc-context";
import { ApiError, askStream } from "../api/client";
import type { AskResponse, Stage } from "../api/types";
import { AnswerView } from "../components/AnswerView";
import { useI18n } from "../i18n/i18n";
import type { MessageKey } from "../i18n/messages";

const MAX_LENGTH = 500; // the API's limit

function errorKey(error: unknown): MessageKey {
  if (error instanceof ApiError) {
    if (error.status === 401) return "errorSignIn";
    if (error.status === 429) return "errorRateLimited";
    if (error.status === 0) return "errorNetwork";
  }
  return "errorUnavailable";
}

export function AskPage() {
  const { t, lang } = useI18n();
  const auth = useAuth();
  const [question, setQuestion] = useState("");
  const [stage, setStage] = useState<Stage | null>(null);
  const abort = useRef<AbortController | null>(null);

  const ask = useMutation<AskResponse, unknown, string>({
    mutationFn: async (q) => {
      abort.current?.abort();
      const controller = new AbortController();
      abort.current = controller;
      setStage(null);
      try {
        return await askStream({
          question: q,
          lang,
          token: auth.user?.access_token ?? "",
          onStage: setStage,
          signal: controller.signal,
        });
      } finally {
        setStage(null);
      }
    },
  });

  const trimmed = question.trim();
  const tooLong = question.length > MAX_LENGTH;

  function submit(e?: FormEvent) {
    e?.preventDefault();
    if (!trimmed || tooLong || ask.isPending) return;
    ask.mutate(trimmed);
  }

  function stageText(s: Stage | null): string {
    if (s?.stage === "writing") return t("stageWriting", { n: s.passages });
    if (s?.stage === "checking") return t("stageChecking", { n: s.claims });
    return t("stageSearching");
  }

  if (auth.isLoading) return <p role="status">{t("signingIn")}</p>;

  if (!auth.isAuthenticated) {
    return (
      <section className="rounded-lg border border-stone-200 bg-white p-6 text-center">
        <h1 className="mb-2 text-xl font-semibold">{t("askTitle")}</h1>
        {auth.error && (
          <p role="alert" className="mb-3 text-sm text-red-800">
            {t("signInFailed", { reason: auth.error.message })}
          </p>
        )}
        <p className="mb-4 text-stone-700">{t("signInToAsk")}</p>
        <button
          type="button"
          onClick={() => void auth.signinRedirect()}
          className="rounded bg-teal-700 px-4 py-2 text-white hover:bg-teal-800"
        >
          {t("signIn")}
        </button>
      </section>
    );
  }

  return (
    <div className="space-y-6">
      <section>
        <h1 className="mb-1 text-xl font-semibold">{t("askTitle")}</h1>
        <p className="mb-4 text-sm text-stone-700">{t("askHelp")}</p>
        <form onSubmit={submit} className="space-y-2">
          <label htmlFor="question" className="block text-sm font-medium">
            {t("questionLabel")}
          </label>
          <textarea
            id="question"
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) submit();
            }}
            rows={3}
            placeholder={t("questionPlaceholder")}
            aria-invalid={tooLong}
            aria-describedby={tooLong ? "question-error" : undefined}
            className="w-full rounded-lg border border-stone-300 bg-white p-3 focus:border-teal-700 focus:outline-2 focus:outline-teal-700"
          />
          {tooLong && (
            <p id="question-error" className="text-sm text-red-800">
              {t("tooLong", { max: MAX_LENGTH })}
            </p>
          )}
          <div className="flex items-center gap-3">
            <button
              type="submit"
              disabled={!trimmed || tooLong || ask.isPending}
              className="rounded bg-teal-700 px-4 py-2 text-white hover:bg-teal-800 disabled:opacity-50"
            >
              {ask.isPending ? t("asking") : t("askButton")}
            </button>
            {ask.isPending && (
              <button
                type="button"
                onClick={() => {
                  abort.current?.abort();
                  ask.reset();
                }}
                className="rounded border border-stone-300 px-4 py-2 hover:bg-stone-100"
              >
                {t("cancel")}
              </button>
            )}
          </div>
        </form>
      </section>

      <div aria-live="polite">
        {ask.isPending && (
          <p role="status" className="flex items-center gap-2 text-stone-700">
            <span className="h-3 w-3 animate-pulse rounded-full bg-teal-700" aria-hidden="true" />
            {stageText(stage)}
          </p>
        )}
      </div>

      {ask.isError && (
        <div role="alert" className="rounded-lg border border-red-300 bg-red-50 p-4">
          <p className="font-semibold text-red-900">{t("errorTitle")}</p>
          <p className="text-sm text-red-900">{t(errorKey(ask.error))}</p>
          {errorKey(ask.error) === "errorSignIn" ? (
            <button
              type="button"
              onClick={() => void auth.signinRedirect()}
              className="mt-2 rounded border border-red-300 px-3 py-1 text-sm"
            >
              {t("signIn")}
            </button>
          ) : (
            <button
              type="button"
              onClick={() => submit()}
              className="mt-2 rounded border border-red-300 px-3 py-1 text-sm"
            >
              {t("tryAgain")}
            </button>
          )}
        </div>
      )}

      {ask.isSuccess && (
        <AnswerView
          answer={ask.data}
          onFollowup={(q) => {
            setQuestion(q);
            ask.mutate(q);
          }}
        />
      )}

      {ask.isIdle && (
        <p className="rounded-lg border border-dashed border-stone-300 p-6 text-center text-sm text-stone-600">
          {t("emptyState")}
        </p>
      )}
    </div>
  );
}
