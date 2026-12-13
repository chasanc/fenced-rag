"use client";

import { useEffect, useRef, useState } from "react";
import { Document, Page, pdfjs } from "react-pdf";
import "react-pdf/dist/Page/AnnotationLayer.css";
import "react-pdf/dist/Page/TextLayer.css";
import { Button } from "@/components/ui/button";
import { escapeHtml, inSnippet } from "@/lib/highlight";

// Must be set in the module that renders the PDF components (react-pdf docs).
pdfjs.GlobalWorkerOptions.workerSrc = new URL(
  "pdfjs-dist/build/pdf.worker.min.mjs",
  import.meta.url,
).toString();

export default function PdfView({
  url,
  page,
  snippet,
}: {
  url: string;
  page: number;
  snippet?: string;
}) {
  const [current, setCurrent] = useState(page);
  const [pages, setPages] = useState(0);
  const [width, setWidth] = useState(0);
  const box = useRef<HTMLDivElement>(null);

  // Reset to the requested page when it (or the file) changes: derive during render, not in an effect.
  const [seen, setSeen] = useState({ page, url });
  if (seen.page !== page || seen.url !== url) {
    setSeen({ page, url });
    setCurrent(page);
  }
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const ro = new ResizeObserver(([e]) => setWidth(Math.floor(e.contentRect.width)));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex items-center gap-2 border-b p-2 text-sm">
        <Button
          variant="outline"
          size="sm"
          aria-label="Previous page"
          disabled={current <= 1}
          onClick={() => setCurrent(current - 1)}
        >
          Prev
        </Button>
        <span aria-live="polite">
          Page {current}
          {pages ? ` of ${pages}` : ""}
        </span>
        <Button
          variant="outline"
          size="sm"
          aria-label="Next page"
          disabled={!pages || current >= pages}
          onClick={() => setCurrent(current + 1)}
        >
          Next
        </Button>
      </div>
      <div ref={box} className="min-h-0 flex-1 overflow-auto bg-muted/30 [&_mark]:bg-amber-300/40 [&_mark]:text-transparent">
        <Document
          file={url}
          onLoadSuccess={(d) => setPages(d.numPages)}
          loading={<p className="p-4 text-sm text-muted-foreground">Loading PDF...</p>}
          error={<p className="p-4 text-sm">Could not load this PDF.</p>}
        >
          {width > 0 && (
            <Page
              pageNumber={Math.min(Math.max(current, 1), pages || current)}
              width={width}
              customTextRenderer={({ str }) =>
                inSnippet(str, snippet, 4) ? `<mark>${escapeHtml(str)}</mark>` : escapeHtml(str)
              }
            />
          )}
        </Document>
      </div>
    </div>
  );
}
