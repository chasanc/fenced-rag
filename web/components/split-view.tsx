"use client";

import { useSyncExternalStore, type ReactNode } from "react";
import { DocPanel } from "@/components/doc-panel";
import { ResizableHandle, ResizablePanel, ResizablePanelGroup } from "@/components/ui/resizable";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import type { ViewTarget } from "@/lib/api";

const QUERY = "(min-width: 1024px)";
const subscribe = (cb: () => void) => {
  const m = window.matchMedia(QUERY);
  m.addEventListener("change", cb);
  return () => m.removeEventListener("change", cb);
};

/** Wide screens: resizable `children | document panel`. Narrow screens: the panel is a Sheet. */
export function SplitView({
  target,
  onClose,
  children,
}: {
  target: ViewTarget | null;
  onClose: () => void;
  children: ReactNode;
}) {
  const wide = useSyncExternalStore(
    subscribe,
    () => window.matchMedia(QUERY).matches,
    () => true,
  );
  if (wide)
    return (
      <ResizablePanelGroup orientation="horizontal" className="min-h-0 flex-1">
        <ResizablePanel defaultSize="45%" minSize="25%">
          {children}
        </ResizablePanel>
        <ResizableHandle withHandle aria-label="Resize document panel" />
        <ResizablePanel defaultSize="55%" minSize="25%">
          <DocPanel target={target} />
        </ResizablePanel>
      </ResizablePanelGroup>
    );
  return (
    <>
      <div className="flex min-h-0 flex-1 flex-col">{children}</div>
      <Sheet open={target !== null} onOpenChange={(o) => !o && onClose()}>
        <SheetContent side="right" className="w-full sm:max-w-xl">
          <SheetHeader>
            <SheetTitle>Document</SheetTitle>
            <SheetDescription className="sr-only">The cited document</SheetDescription>
          </SheetHeader>
          <div className="min-h-0 flex-1">
            <DocPanel target={target} />
          </div>
        </SheetContent>
      </Sheet>
    </>
  );
}
