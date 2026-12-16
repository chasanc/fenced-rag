"use client";

import { useCallback, useEffect, useState } from "react";
import { SplitView } from "@/components/split-view";
import { Button } from "@/components/ui/button";
import { describeError, getJson, type DocInfo, type ViewTarget } from "@/lib/api";

export default function Documents() {
  const [refreshing, setRefreshing] = useState(false);
  const [docs, setDocs] = useState<DocInfo[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [target, setTarget] = useState<ViewTarget | null>(null);

  // A failed load keeps the list already on screen and shows the error above it.
  const load = useCallback(
    (signal?: AbortSignal) =>
      getJson<DocInfo[]>("/api/documents", signal)
        .then((l) => {
          setError(null);
          setDocs(l);
        })
        .catch((e) => !signal?.aborted && setError(describeError(e))),
    [],
  );

  useEffect(() => {
    const ac = new AbortController();
    load(ac.signal);
    return () => ac.abort();
  }, [load]);

  // Manual on purpose: the list query is heavy, so no polling while an ingest runs.
  const refresh = () => {
    setRefreshing(true);
    load().finally(() => setRefreshing(false));
  };

  const groups = new Map<string, DocInfo[]>();
  for (const d of docs ?? []) groups.set(d.collection_display, [...(groups.get(d.collection_display) ?? []), d]);

  return (
    <SplitView target={target} onClose={() => setTarget(null)}>
      <div className="h-full overflow-y-auto p-4">
        <div className="mb-3 flex items-center gap-2">
          <h1 className="text-lg font-semibold">Documents</h1>
          {docs && <span className="text-xs text-muted-foreground">{docs.length}</span>}
          <Button
            variant="ghost"
            size="sm"
            className="ml-auto text-xs text-muted-foreground"
            disabled={refreshing}
            onClick={refresh}
          >
            {refreshing ? "Refreshing..." : "Refresh"}
          </Button>
        </div>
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
