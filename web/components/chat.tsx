"use client";

import { Fragment, type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AssistantRuntimeProvider,
  AuiIf,
  ComposerPrimitive,
  type ExportedMessageRepository,
  MessagePrimitive,
  ThreadPrimitive,
  useAuiState,
  useLocalRuntime,
} from "@assistant-ui/react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { getJson, toTarget, type AdminStats, type ViewTarget } from "@/lib/api";
import { makeAdapter, type AnswerMeta } from "@/lib/chat-adapter";

type Open = (t: ViewTarget) => void;

// In JS memory only (never web storage): answers may quote restricted documents. A reload or logout clears it.
let savedThread: ExportedMessageRepository | undefined;
let savedChosen: string[] = [];
export function clearSavedChat() {
  savedThread = undefined;
  savedChosen = [];
}

/** Renders line by line: "- " lines become one bullet list, other lines paragraphs; [n] markers become clickable chips (a marker without a source stays plain text). */
function Answer({ text, meta, open }: { text: string; meta?: AnswerMeta; open: Open }) {
  const sources = meta?.sources ?? [];
  // The chip stays glued to the word before it and the punctuation after it (no lone "2" on a new line).
  const chips = (line: string): ReactNode =>
    line.split(/(\S*\s*\[\d+\][.,;:!?)]*)/).map((part, i) =>
      i % 2 ? <span key={i} className="whitespace-nowrap">{chip(part)}</span> : <Fragment key={i}>{part}</Fragment>,
    );
  const chip = (text: string) =>
    text.split(/(\[\d+\])/).map((part, i) => {
      const n = /^\[(\d+)\]$/.exec(part)?.[1];
      const src = n ? sources[Number(n) - 1] : undefined;
      if (!src) return <Fragment key={i}>{part}</Fragment>;
      return (
        <Badge
          key={i}
          render={<button type="button" />}
          className="mx-0.5 cursor-pointer align-baseline focus-visible:ring-2 focus-visible:ring-ring"
          aria-label={`Open source ${n}: ${src.title}${src.page ? `, page ${src.page}` : ""}`}
          onClick={() => open(toTarget(src))}
        >
          {n}
        </Badge>
      );
    });

  const blocks: ReactNode[] = [];
  let items: string[] = [];
  const flush = () => {
    if (!items.length) return;
    blocks.push(
      <ul key={blocks.length} className="list-disc space-y-1 pl-5">
        {items.map((it, i) => (
          <li key={i}>{chips(it)}</li>
        ))}
      </ul>,
    );
    items = [];
  };
  for (const raw of text.split("\n")) {
    const line = raw.trim();
    const bullet = /^[-*] +(.*)$/.exec(line);
    if (bullet) items.push(bullet[1]);
    else {
      flush();
      if (line) blocks.push(<p key={blocks.length}>{chips(line)}</p>);
    }
  }
  flush();
  return <div className="space-y-2">{blocks}</div>;
}

function AssistantMessage({ open }: { open: Open }) {
  const message = useAuiState((s) => s.message);
  const text = message.content.map((p) => (p.type === "text" ? p.text : "")).join("");
  const meta = message.metadata?.custom as AnswerMeta | undefined;
  const running = message.status?.type === "running";
  return (
    <MessagePrimitive.Root className="flex justify-start">
      {meta?.refused ? (
        <Card className="max-w-[85%] gap-1 border-dashed bg-muted/50 px-4 py-3 text-sm text-muted-foreground">
          <strong className="text-foreground">Not in the documents</strong>
          <span>{text}</span>
        </Card>
      ) : (
        <div className="max-w-[85%] rounded-2xl bg-muted px-4 py-2.5 text-sm">
          {running && !text ? <span className="text-muted-foreground">Searching the documents...</span> : null}
          <Answer text={text} meta={meta} open={open} />
          {meta?.sources?.length ? (
            <ul className="mt-2 flex flex-wrap gap-1 text-xs text-muted-foreground" aria-label="Sources">
              {meta.sources.map((s, i) => (
                <li key={s.chunk_id}>
                  <Button variant="link" size="xs" className="h-auto p-0" onClick={() => open(toTarget(s))}>
                    [{i + 1}] {s.title}
                    {s.page ? ` p. ${s.page}` : ""}
                  </Button>
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      )}
    </MessagePrimitive.Root>
  );
}

function UserMessage() {
  return (
    <MessagePrimitive.Root className="flex justify-end">
      <div className="max-w-[85%] rounded-2xl bg-primary px-4 py-2.5 text-sm text-primary-foreground">
        <MessagePrimitive.Parts />
      </div>
    </MessagePrimitive.Root>
  );
}

export function Chat({ onOpen }: { onOpen: Open }) {
  const openRef = useRef(onOpen);
  // The top source opens by itself after each cited answer.
  const picked = useRef<string[]>([]);
  // Latest-value refs: written after commit, read only when the adapter runs (event time).
  const openLatest = useCallback((sources: Parameters<Parameters<typeof makeAdapter>[0]>[0]) => openRef.current(toTarget(sources[0])), []);
  const pickedLatest = useCallback(() => picked.current, []);
  const adapter = useMemo(() => makeAdapter(openLatest, pickedLatest), [openLatest, pickedLatest]);
  // Only an admin session gets the stats (401 otherwise), so a list here means the tier picker shows.
  const [tiers, setTiers] = useState<AdminStats["collections"]>([]);
  const [chosen, setChosen] = useState<string[]>(savedChosen);
  useEffect(() => {
    openRef.current = onOpen;
    picked.current = chosen;
  });
  useEffect(() => {
    getJson<AdminStats>("/api/admin/stats").then((s) => setTiers(s.collections)).catch(() => {});
  }, []);
  const runtime = useLocalRuntime(adapter);
  // Keep the thread across page switches: restore on mount, save on unmount.
  useEffect(() => {
    if (savedThread) runtime.thread.import(savedThread);
    return () => {
      savedThread = runtime.thread.export();
      savedChosen = picked.current;
    };
  }, [runtime]);
  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <ThreadPrimitive.Root className="flex h-full min-h-0 flex-col">
        <ThreadPrimitive.Viewport className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto p-4">
          <AuiIf condition={(s) => s.thread.isEmpty}>
            <p className="text-sm text-muted-foreground">
              Ask a question. Answers come only from the indexed documents, with their sources.
            </p>
          </AuiIf>
          <ThreadPrimitive.Messages>
            {({ message }) =>
              message.role === "user" ? <UserMessage /> : <AssistantMessage open={onOpen} />
            }
          </ThreadPrimitive.Messages>
        </ThreadPrimitive.Viewport>
        {tiers.length > 0 && (
          <fieldset className="flex flex-wrap items-center gap-3 border-t px-3 pt-2 text-xs">
            <legend className="sr-only">Collections to search</legend>
            <span className="text-muted-foreground">Search in (none = public):</span>
            {tiers.map((t) => (
              <label key={t.name} className="flex items-center gap-1.5">
                <Checkbox
                  checked={chosen.includes(t.name)}
                  onCheckedChange={(on) =>
                    setChosen(on ? [...chosen, t.name] : chosen.filter((n) => n !== t.name))
                  }
                />
                {t.display_name}
              </label>
            ))}
          </fieldset>
        )}
        <ComposerPrimitive.Root className="flex items-end gap-2 border-t p-3">
          <ComposerPrimitive.Input
            aria-label="Your question"
            placeholder="Ask about the documents..."
            maxLength={500}
            rows={1}
            className="min-h-9 flex-1 resize-none rounded-lg border bg-background px-3 py-2 text-sm focus-visible:outline-2 focus-visible:outline-ring"
          />
          <ComposerPrimitive.Send asChild>
            <Button type="submit">Send</Button>
          </ComposerPrimitive.Send>
        </ComposerPrimitive.Root>
      </ThreadPrimitive.Root>
    </AssistantRuntimeProvider>
  );
}
