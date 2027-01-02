// Shapes of the backend responses used by the web app (backend/app/api/ask.py).

export type Lang = "en" | "ja";

export interface Source {
  n: number;
  document_id: number;
  title: string | null;
  url: string;
  agency: string;
  topic: string;
  pages: number[];
  page_updated_at: string | null;
  last_checked_at: string | null;
  status: "fresh" | "refreshed" | "unverified";
  changed: boolean;
}

export interface Claim {
  text: string;
  chunk_ids: number[];
  sources: number[];
  supported: boolean | null;
}

export interface AskResponse {
  status: "answered" | "not_covered";
  lang: Lang;
  answer: string;
  claims: Claim[];
  sources: Source[];
  followups: string[];
  freshness: "fresh" | "changed" | "unverified" | null;
  disclaimer: string;
  warnings: string[];
  citation_check: "done" | "failed" | "off";
  unsupported_claims: number;
}

export type Stage =
  | { stage: "searching" }
  | { stage: "writing"; passages: number }
  | { stage: "checking"; claims: number };

/** An RFC 9457 problem, as the API sends errors. */
export interface Problem {
  title: string;
  status: number;
  detail?: string;
}
