"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { clearSavedChat } from "@/components/chat";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { HttpError, describeError, getJson, postJson, type AdminStats } from "@/lib/api";

type Purge = { count: number; dry_run: boolean };

export default function Admin() {
  const router = useRouter();
  const [stats, setStats] = useState<AdminStats | null>(null);
  const [config, setConfig] = useState<Record<string, string | number> | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [days, setDays] = useState("90");
  const [dry, setDry] = useState<number | null>(null);
  const [done, setDone] = useState<string | null>(null);

  // Any admin call that gets a 401 sends the visitor to /login.
  const fail = useCallback(
    (e: unknown) => {
      if (e instanceof HttpError && e.status === 401) router.replace("/login");
      else setError(describeError(e));
    },
    [router],
  );
  const load = useCallback(
    () => getJson<AdminStats>("/api/admin/stats").then(setStats).catch(fail),
    [fail],
  );

  useEffect(() => {
    load();
    getJson<Record<string, string | number>>("/api/admin/config").then(setConfig).catch(fail);
  }, [load, fail]);

  const purge = (dry_run: boolean) => postJson<Purge>("/api/admin/logs/purge", { days: Number(days), dry_run });

  async function logout() {
    await postJson("/api/admin/logout", {}).catch(() => {});
    clearSavedChat();
    router.replace("/login");
  }

  if (!stats && !error) return <p className="p-6 text-sm text-muted-foreground">Loading...</p>;
  return (
    <div className="h-full overflow-y-auto p-4">
      <div className="mb-4 flex items-center justify-between">
        <h1 className="text-lg font-semibold">Admin</h1>
        <Button variant="outline" onClick={logout}>Sign out</Button>
      </div>
      {error && <p role="alert" className="mb-3 text-sm">{error}</p>}
      {stats && (
        <div className="mb-6 grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          <Card>
            <CardHeader><CardTitle>Queries, last 30 days</CardTitle></CardHeader>
            <CardContent className="text-sm">
              <p>{stats.queries_30d} asked, {stats.refused_30d} refused</p>
              <ul className="text-muted-foreground">
                {Object.entries(stats.refusals_by_reason).map(([r, n]) => (
                  <li key={r}>{r}: {n}</li>
                ))}
              </ul>
            </CardContent>
          </Card>
          <Card>
            <CardHeader><CardTitle>This month</CardTitle></CardHeader>
            <CardContent className="text-sm">
              <p>{(stats.month.input_tokens + stats.month.output_tokens).toLocaleString()} of {stats.month.token_cap.toLocaleString()} tokens</p>
              <p className="text-muted-foreground">${stats.month.cost_usd.toFixed(4)} over {stats.month.requests} model calls</p>
            </CardContent>
          </Card>
          <Card>
            <CardHeader><CardTitle>Query log</CardTitle></CardHeader>
            <CardContent className="text-sm">
              <p>{stats.query_log_rows} rows</p>
              <p className="text-muted-foreground">oldest: {stats.query_log_oldest?.slice(0, 10) ?? "none"}</p>
            </CardContent>
          </Card>
          <Card className="md:col-span-2 xl:col-span-3">
            <CardHeader><CardTitle>Collections</CardTitle></CardHeader>
            <CardContent>
              <Table>
                <TableHeader>
                  <TableRow><TableHead>Collection</TableHead><TableHead>Documents</TableHead><TableHead>Chunks</TableHead></TableRow>
                </TableHeader>
                <TableBody>
                  {stats.collections.map((c) => (
                    <TableRow key={c.name}>
                      <TableCell>{c.display_name} <span className="text-muted-foreground">({c.name})</span></TableCell>
                      <TableCell>{c.documents}</TableCell>
                      <TableCell>{c.chunks}</TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </CardContent>
          </Card>
        </div>
      )}

      <h2 className="mb-2 font-medium">Clear old query logs</h2>
      <form
        className="mb-6 flex items-center gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          setDone(null);
          purge(true).then((r) => setDry(r.count)).catch(fail);
        }}
      >
        <Input
          type="number" min={1} max={3650} required value={days}
          onChange={(e) => setDays(e.target.value)}
          aria-label="Delete logs older than this many days" className="w-28"
        />
        <span className="text-sm">days</span>
        <Button type="submit" variant="outline">Dry run</Button>
        {done && <span role="status" className="text-sm">{done}</span>}
      </form>
      <AlertDialog open={dry !== null} onOpenChange={(open) => !open && setDry(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Delete {dry} log rows?</AlertDialogTitle>
            <AlertDialogDescription>
              {dry} rows older than {days} days will be deleted. This cannot be undone.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              onClick={() =>
                purge(false)
                  .then((r) => { setDone(`Deleted ${r.count} rows.`); load(); })
                  .catch(fail)
              }
            >
              Delete
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <h2 className="mb-2 font-medium">Settings</h2>
      {config && (
        <Table>
          <TableHeader><TableRow><TableHead>Setting</TableHead><TableHead>Value</TableHead></TableRow></TableHeader>
          <TableBody>
            {Object.entries(config).map(([k, v]) => (
              <TableRow key={k}><TableCell className="font-mono text-xs">{k}</TableCell><TableCell>{String(v)}</TableCell></TableRow>
            ))}
          </TableBody>
        </Table>
      )}
    </div>
  );
}
