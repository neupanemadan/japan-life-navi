import type { ReactNode } from "react";
import { NavLink } from "react-router";
import { useAuth } from "react-oidc-context";
import type { Lang } from "../api/types";
import { useI18n } from "../i18n/i18n";

export function Layout({ children }: { children: ReactNode }) {
  const { t, lang, setLang } = useI18n();
  const auth = useAuth();
  const name = auth.user?.profile.preferred_username ?? auth.user?.profile.sub;

  return (
    <div className="flex min-h-screen flex-col bg-stone-50 text-stone-900">
      <a href="#main" className="sr-only focus:not-sr-only focus:absolute focus:p-2">
        {t("skipToContent")}
      </a>
      <header className="border-b border-stone-200 bg-white">
        <div className="mx-auto flex max-w-4xl flex-wrap items-center gap-4 px-4 py-3">
          <div className="mr-auto">
            <NavLink to="/" className="text-lg font-semibold text-teal-800">
              {t("appName")}
            </NavLink>
            <p className="text-sm text-stone-600">{t("tagline")}</p>
          </div>
          <nav aria-label="Main">
            <NavLink
              to="/"
              className={({ isActive }) =>
                `rounded px-2 py-1 text-sm ${isActive ? "font-semibold text-teal-800 underline" : "text-stone-700"}`
              }
            >
              {t("navAsk")}
            </NavLink>
          </nav>
          <label className="flex items-center gap-2 text-sm">
            <span>{t("language")}</span>
            <select
              value={lang}
              onChange={(e) => setLang(e.target.value as Lang)}
              className="rounded border border-stone-300 bg-white px-2 py-1"
            >
              <option value="en">English</option>
              <option value="ja">日本語</option>
            </select>
          </label>
          {auth.isAuthenticated ? (
            <div className="flex items-center gap-2 text-sm">
              <span className="text-stone-600">{t("signedInAs", { name: name ?? "" })}</span>
              <button
                type="button"
                onClick={() => void auth.signoutRedirect()}
                className="rounded border border-stone-300 px-3 py-1 hover:bg-stone-100"
              >
                {t("signOut")}
              </button>
            </div>
          ) : (
            <button
              type="button"
              onClick={() => void auth.signinRedirect()}
              disabled={auth.isLoading}
              className="rounded bg-teal-700 px-3 py-1 text-sm text-white hover:bg-teal-800 disabled:opacity-50"
            >
              {t("signIn")}
            </button>
          )}
        </div>
      </header>
      <main id="main" className="mx-auto w-full max-w-4xl flex-1 px-4 py-6">
        {children}
      </main>
      <footer className="border-t border-stone-200 py-4 text-center text-xs text-stone-600">
        {t("footer")}
      </footer>
    </div>
  );
}
