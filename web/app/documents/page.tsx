"use client";

import { useEffect, useState } from "react";
import { SplitView } from "@/components/split-view";
import { Button } from "@/components/ui/button";
import { describeError, getJson, type DocInfo, type ViewTarget } from "@/lib/api";

export default function Documents() {
  const [docs, setDocs] = useState<DocInfo[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [target, setTarget] = useState<ViewTarget | null>(null);

  useEffect(() => {
    const ac = new AbortController();
    getJson<DocInfo[]>("/api/documents", ac.signal)
      .then(setDocs)
      .catch((e) => !ac.signal.aborted && setError(describeError(e)));
    return () => ac.abort();
  }, []);

  const groups = new Map<string, DocInfo[]>();
  for (const d of docs ?? []) groups.set(d.collection_display, [...(groups.get(d.collection_display) ?? []), d]);

  return (
    <SplitView target={target} onClose={() => setTarget(null)}>
      <div className="h-full overflow-y-auto p-4">
        <h1 className="mb-3 text-lg font-semibold">Documents</h1>
        {error && <p role="alert" className="text-sm">{error}</p>}
        {!docs && !error && <p className="text-sm text-muted-foreground">Loading...</p>}
        {docs?.length === 0 && <p className="text-sm text-muted-foreground">No documents are indexed yet.</p>}
        {[...groups].map(([name, list]) => (
          <section key={name} className="mb-5" aria-labelledby={`g-${name}`}>
            <h2 id={`g-${name}`} className="mb-1 text-sm font-medium text-muted-foreground">{name}</h2>
            <ul>
              {list.map((d) => (
                <li key={d.doc_id}>
                  <Button
                    variant="ghost"
                    className="h-auto w-full justify-start py-2 text-left"
                    onClick={() => setTarget({ docId: d.doc_id, title: d.title })}
                  >
                    {d.title}
                    <span className="ml-2 text-xs uppercase text-muted-foreground">
                      {d.format}
                      {d.pages ? `, ${d.pages} pages` : ""}
                    </span>
                  </Button>
                </li>
              ))}
            </ul>
          </section>
        ))}
      </div>
    </SplitView>
  );
}
