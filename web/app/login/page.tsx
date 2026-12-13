"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { describeError, postJson } from "@/lib/api";

export default function Login() {
  const router = useRouter();
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const password = new FormData(e.currentTarget).get("password") as string;
    setBusy(true);
    setError(null);
    try {
      await postJson("/api/admin/login", { password });
      router.push("/admin");
    } catch (err) {
      setError(describeError(err));
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="flex max-w-sm flex-col gap-3 p-6">
      <h1 className="text-lg font-semibold">Admin sign-in</h1>
      <Input name="password" type="password" aria-label="Password" autoComplete="current-password" required />
      {error && <p role="alert" className="text-sm">{error}</p>}
      <Button type="submit" disabled={busy}>Sign in</Button>
    </form>
  );
}
