"use client";

import { Button } from "@/components/ui/button";

export default function Error({ reset }: { error: Error; reset: () => void }) {
  return (
    <div role="alert" className="flex flex-col items-start gap-3 p-6">
      <h1 className="text-lg font-semibold">Something went wrong</h1>
      <Button onClick={reset}>Try again</Button>
    </div>
  );
}
