"use client";

import { useState } from "react";
import { Chat } from "@/components/chat";
import { SplitView } from "@/components/split-view";
import type { ViewTarget } from "@/lib/api";

export default function Home() {
  const [target, setTarget] = useState<ViewTarget | null>(null);
  return (
    <SplitView target={target} onClose={() => setTarget(null)}>
      <Chat onOpen={setTarget} />
    </SplitView>
  );
}
