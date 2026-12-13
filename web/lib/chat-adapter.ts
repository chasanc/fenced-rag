import type { ChatModelAdapter } from "@assistant-ui/react";
import { HttpError, describeError, type ChatReply, type Source } from "./api";

export type AnswerMeta = { refused: boolean; refusal: string | null; sources: Source[]; error?: boolean };

/** One adapter: POST /api/chat (same origin) with the last user question; `onSources` fires after a cited answer. */
export function makeAdapter(
  onSources: (sources: Source[]) => void,
  getCollections: () => string[] = () => [],
): ChatModelAdapter {
  return {
    async run({ messages, abortSignal }) {
      const last = messages[messages.length - 1];
      const question = last.content.flatMap((p) => (p.type === "text" ? [p.text] : [])).join("\n");
      const reply = (text: string, meta: AnswerMeta) => ({
        content: [{ type: "text" as const, text }],
        metadata: { custom: meta },
      });
      try {
        const r = await fetch("/api/chat", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ question, collections: getCollections() }), // the server ignores it for anonymous visitors
          signal: abortSignal,
        });
        if (!r.ok) throw new HttpError(r.status, Number(r.headers.get("Retry-After")) || null);
        const data: ChatReply = await r.json();
        if (!data.refused && data.sources.length) onSources(data.sources);
        return reply(data.answer, {
          refused: data.refused,
          refusal: data.refusal,
          sources: data.sources,
        });
      } catch (e) {
        if (abortSignal.aborted) throw e;
        return reply(describeError(e), { refused: false, refusal: null, sources: [], error: true });
      }
    },
  };
}
