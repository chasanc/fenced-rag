"use client";

import dynamic from "next/dynamic";
import { useEffect, useMemo, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { HttpError, describeError, getJson, type DocInfo, type ViewTarget } from "@/lib/api";
import { markHtml } from "@/lib/highlight";

// pdf.js needs the browser, so the PDF viewer is never rendered on the server.
const PdfView = dynamic(() => import("./pdf-view"), {
  ssr: false,
  loading: () => <p className="p-4 text-sm text-muted-foreground">Loading PDF...</p>,
});

let formats: Promise<Map<string, string>> | null = null;
function docFormat(id: string): Promise<string | undefined> {
  formats ??= getJson<DocInfo[]>("/api/documents")
    .then((l) => new Map(l.map((d) => [d.doc_id, d.format])))
    .catch((e) => {
      formats = null; // retry on the next open
      throw e;
    });
  return formats.then((m) => m.get(id));
}

type State = { id: string; kind: "pdf" | "html" | "error"; html?: string; error?: string };

export function DocPanel({ target }: { target: ViewTarget | null }) {
  const [state, setState] = useState<State | null>(null);
  const id = target?.docId;
  const frame = useRef<HTMLIFrameElement>(null);
  const [hit, setHit] = useState({ at: 0, count: 0 });

  // Scrolls the frame to highlight number `at` (wrapping around) and remembers where it is.
  const goTo = (at: number) => {
    const marks = frame.current?.contentDocument?.querySelectorAll("mark");
    if (!marks?.length) return setHit({ at: 0, count: 0 });
    const i = ((at % marks.length) + marks.length) % marks.length;
    marks[i].scrollIntoView({ block: "center" });
    setHit({ at: i, count: marks.length });
  };

  useEffect(() => {
    if (!id) return;
    const ac = new AbortController();
    (async () => {
      try {
        const format = await docFormat(id);
        if (format === undefined) throw new HttpError(404, null);
        if (format === "pdf") return setState({ id, kind: "pdf" });
        const r = await fetch(`/api/documents/${id}/html`, { signal: ac.signal });
        if (!r.ok) throw new HttpError(r.status, Number(r.headers.get("Retry-After")) || null);
        setState({ id, kind: "html", html: await r.text() });
      } catch (e) {
        if (!ac.signal.aborted) setState({ id, kind: "error", error: describeError(e) });
      }
    })();
    return () => ac.abort();
  }, [id]);

  const srcDoc = useMemo(
    () => (state?.kind === "html" && state.html ? markHtml(state.html, target?.snippet) : ""),
    [state, target?.snippet],
  );

  if (!target)
    return (
      <p className="p-4 text-sm text-muted-foreground">
        Select a source or a document to see it here.
      </p>
    );
  const ready = state?.id === target.docId ? state : null;
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex items-center gap-2 border-b p-2">
        <h2 className="min-w-0 flex-1 truncate text-sm font-medium">{target.title}</h2>
        {ready?.kind === "html" && hit.count > 0 && (
          <Button variant="outline" size="sm" onClick={() => goTo(hit.at + 1)}>
            Next highlight ({hit.at + 1}/{hit.count})
          </Button>
        )}
      </div>
      <div className="min-h-0 flex-1">
        {!ready && <p className="p-4 text-sm text-muted-foreground">Loading...</p>}
        {ready?.kind === "error" && <p role="alert" className="p-4 text-sm">{ready.error}</p>}
        {ready?.kind === "pdf" && (
          <PdfView url={`/api/documents/${target.docId}`} page={target.page ?? 1} snippet={target.snippet} />
        )}
        {ready?.kind === "html" && (
          // No allow-scripts: the document cannot run code, even if sanitizing missed something.
          // allow-same-origin only lets this page scroll the frame to the first highlight.
          <iframe
            ref={frame}
            title={target.title}
            sandbox="allow-same-origin"
            srcDoc={srcDoc}
            onLoad={() => goTo(0)}
            className="h-full w-full bg-white"
          />
        )}
      </div>
    </div>
  );
}
