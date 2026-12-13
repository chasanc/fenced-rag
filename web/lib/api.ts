export type Source = {
  doc_id: string;
  title: string;
  page: number | null;
  chunk_id: string;
  score: number | null;
  snippet: string;
};

export type ChatReply = {
  answer: string;
  refused: boolean;
  refusal: string | null;
  sources: Source[];
};

export type DocInfo = {
  doc_id: string;
  title: string;
  collection: string;
  collection_display: string;
  format: string;
  pages?: number;
};

/** What the document panel shows: the file, the cited page and the snippet to highlight. */
export type ViewTarget = {
  docId: string;
  title: string;
  page?: number | null;
  snippet?: string;
};

export const toTarget = (s: Source): ViewTarget => ({
  docId: s.doc_id,
  title: s.title,
  page: s.page,
  snippet: s.snippet,
});

export class HttpError extends Error {
  constructor(
    public status: number,
    public retryAfter: number | null,
  ) {
    super(`HTTP ${status}`);
  }
}

export async function getJson<T>(url: string, signal?: AbortSignal): Promise<T> {
  const r = await fetch(url, { signal });
  if (!r.ok) throw new HttpError(r.status, Number(r.headers.get("Retry-After")) || null);
  return r.json();
}

export async function postJson<T>(url: string, body: unknown): Promise<T> {
  const r = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!r.ok) throw new HttpError(r.status, Number(r.headers.get("Retry-After")) || null);
  return r.json();
}

export type AdminStats = {
  queries_30d: number;
  refused_30d: number;
  refusals_by_reason: Record<string, number>;
  query_log_rows: number;
  query_log_oldest: string | null;
  month: { input_tokens: number; output_tokens: number; cost_usd: number; requests: number; token_cap: number };
  collections: { name: string; display_name: string; documents: number; chunks: number }[];
};

export function describeError(e: unknown): string {
  if (e instanceof HttpError) {
    if (e.status === 429)
      return `Too many requests. Please try again in ${e.retryAfter ?? "a few"} seconds.`;
    if (e.status === 401) return "Wrong password.";
    if (e.status === 404) return "That document is not available.";
    if (e.status === 503) return "The service is temporarily unavailable. Please try again later.";
  }
  return "Something went wrong. Please try again.";
}
