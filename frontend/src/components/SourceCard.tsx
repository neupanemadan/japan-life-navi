import type { Source } from "../api/types";
import { useI18n } from "../i18n/i18n";

const STATUS_STYLE: Record<Source["status"], string> = {
  fresh: "bg-emerald-100 text-emerald-900",
  refreshed: "bg-emerald-100 text-emerald-900",
  unverified: "bg-amber-100 text-amber-900",
};

export function SourceCard({ source }: { source: Source }) {
  const { t, formatDate } = useI18n();
  const status = {
    fresh: t("sourceFresh"),
    refreshed: t("sourceRefreshed"),
    unverified: t("sourceUnverified"),
  }[source.status];

  return (
    <li id={`source-${source.n}`} className="rounded-lg border border-stone-200 bg-white p-4">
      <div className="flex items-start gap-3">
        <span
          className="mt-0.5 inline-flex h-6 min-w-6 items-center justify-center rounded-full bg-teal-700 px-1 text-xs font-semibold text-white"
          aria-label={t("citationLabel", { n: source.n })}
        >
          {source.n}
        </span>
        <div className="min-w-0 flex-1">
          <a
            href={source.url}
            target="_blank"
            rel="noopener noreferrer"
            className="font-medium break-words text-teal-800 underline hover:text-teal-950"
          >
            {source.title ?? source.url}
          </a>
          <p className="text-sm text-stone-600">
            {source.agency}
            {source.pages.length > 0 && ` · ${t("pages", { pages: source.pages.join(", ") })}`}
          </p>
          <p className="mt-1 text-sm text-stone-700">
            {source.page_updated_at
              ? t("sourceUpdated", { date: formatDate(source.page_updated_at) })
              : t("sourceDatesUnknown")}
            {source.last_checked_at &&
              ` · ${t("sourceChecked", { date: formatDate(source.last_checked_at) })}`}
          </p>
          <div className="mt-2 flex flex-wrap gap-2 text-xs">
            <span className={`rounded px-2 py-0.5 ${STATUS_STYLE[source.status]}`}>{status}</span>
            {source.changed && (
              <span className="rounded bg-amber-100 px-2 py-0.5 text-amber-900">
                {t("sourceChanged")}
              </span>
            )}
          </div>
        </div>
      </div>
    </li>
  );
}
