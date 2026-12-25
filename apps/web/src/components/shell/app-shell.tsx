"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Dialog as D, DropdownMenu as M } from "radix-ui";
import { Bell, ClipboardCheck, Menu, Monitor, Moon, OctagonX, Sun, UserRound, X } from "lucide-react";
import { api } from "@/lib/api/client";
import { useAct, useGet, useMe, type Me } from "@/lib/api/hooks";
import { useTheme, type ThemeChoice } from "@/components/providers";
import { Button, ConfirmButton } from "@/components/ui/button";
import { ErrorState, Skeleton } from "@/components/ui/feedback";
import { Input } from "@/components/ui/form";
import { cn, fmtDateTime, type Rec } from "@/lib/utils";
import { isActive, NAV } from "./nav";

/** `compact` keeps only the mark on phone-width screens, where the top bar has no room for the name. */
function Brand({ compact = false }: { compact?: boolean }) {
  return (
    <Link href="/" className="flex items-center gap-2.5 text-ink no-underline hover:no-underline" aria-label="CareerPilot, dashboard">
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img src="/icon.svg" alt="" width={28} height={28} className="shrink-0 rounded-sm" />
      <span className={cn("font-display text-lg font-semibold tracking-tight", compact && "hidden sm:inline")}>CareerPilot</span>
    </Link>
  );
}

function NavList({ onNavigate }: { onNavigate?: () => void }) {
  const pathname = usePathname();
  return (
    <nav aria-label="Main" className="flex flex-col gap-4">
      {NAV.map((group) => (
        <div key={group.label}>
          <p className="mb-1 px-3 text-xs font-semibold text-ink-2" id={`nav-${group.label}`}>
            {group.label}
          </p>
          <ul aria-labelledby={`nav-${group.label}`} className="flex flex-col">
            {group.items.map((item) => {
              const active = isActive(pathname, item);
              const Icon = item.icon;
              return (
                <li key={item.href}>
                  <Link
                    href={item.href}
                    onClick={onNavigate}
                    aria-current={active ? "page" : undefined}
                    className={cn(
                      "flex items-center gap-2.5 border-l-[3px] px-3 py-1.5 text-sm no-underline hover:no-underline",
                      active ? "border-airway bg-surface font-semibold text-ink" : "border-transparent text-ink-2 hover:bg-surface hover:text-ink",
                    )}
                  >
                    <Icon size={17} aria-hidden className="shrink-0" />
                    {item.label}
                  </Link>
                </li>
              );
            })}
          </ul>
        </div>
      ))}
    </nav>
  );
}

function ThemeMenu() {
  const { choice, resolved, setChoice } = useTheme();
  const Icon = choice === "system" ? Monitor : resolved === "dark" ? Moon : Sun;
  const options: Array<[ThemeChoice, string]> = [
    ["system", "Match this device"],
    ["light", "Light"],
    ["dark", "Dark"],
  ];
  return (
    <M.Root>
      <M.Trigger asChild>
        <Button variant="ghost" size="icon" aria-label={`Theme: ${choice === "system" ? "matches this device" : choice}`} data-testid="theme-menu">
          <Icon size={18} aria-hidden />
        </Button>
      </M.Trigger>
      <M.Portal>
        <M.Content align="end" sideOffset={6} className="z-50 min-w-48 rounded-md border border-rule bg-surface p-1 text-sm">
          <M.RadioGroup value={choice} onValueChange={(v) => setChoice(v as ThemeChoice)}>
            {options.map(([value, label]) => (
              <M.RadioItem key={value} value={value} data-testid={`theme-${value}`} className="flex cursor-default items-center gap-2 rounded-sm px-2.5 py-1.5 outline-none data-[highlighted]:bg-sunken data-[state=checked]:font-semibold">
                <span aria-hidden className={cn("h-2 w-2 rounded-full", choice === value ? "bg-airway" : "bg-transparent")} />
                {label}
              </M.RadioItem>
            ))}
          </M.RadioGroup>
        </M.Content>
      </M.Portal>
    </M.Root>
  );
}

function AccountMenu({ me }: { me: Me }) {
  const router = useRouter();
  const qc = useQueryClient();
  const logout = useAct(() => api.post("/auth/logout"), {
    invalidate: false,
    onDone: () => {
      api.setCsrf(null);
      qc.clear();
      router.replace("/login");
    },
  });
  return (
    <M.Root>
      <M.Trigger asChild>
        <Button variant="ghost" size="icon" aria-label="Account" data-testid="account-menu">
          <UserRound size={18} aria-hidden />
        </Button>
      </M.Trigger>
      <M.Portal>
        <M.Content align="end" sideOffset={6} className="z-50 min-w-60 rounded-md border border-rule bg-surface p-1 text-sm">
          <div className="border-b border-rule px-2.5 py-2">
            <p className="font-semibold text-ink" data-testid="account-name">
              {me.user.full_name}
            </p>
            <p className="break-all text-xs text-ink-2">{me.user.email}</p>
            <p className="mt-1 text-xs text-ink-2">
              {me.account.name}, {me.role}
            </p>
          </div>
          <M.Item asChild className="block cursor-default rounded-sm px-2.5 py-1.5 text-ink no-underline outline-none data-[highlighted]:bg-sunken">
            <Link href="/settings">Settings</Link>
          </M.Item>
          <M.Item onSelect={() => logout.mutate()} data-testid="sign-out" className="cursor-default rounded-sm px-2.5 py-1.5 outline-none data-[highlighted]:bg-sunken">
            Sign out
          </M.Item>
        </M.Content>
      </M.Portal>
    </M.Root>
  );
}

/** Emergency stop. Stopping is one deliberate press with a reason; resuming is a separate deliberate press. */
function EmergencyStop({ active }: { active: boolean }) {
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  const act = useAct((body: { active: boolean; reason: string }) => api.post("/account/emergency-stop", body), {
    success: (_r, a) => (a.active ? "Automation stopped. Nothing will be sent or submitted." : "Automation resumed."),
    onDone: () => {
      setOpen(false);
      setReason("");
    },
  });
  if (active) return null;
  return (
    <>
      <Button variant="danger" size="sm" onClick={() => setOpen(true)} data-testid="emergency-stop">
        <OctagonX size={16} aria-hidden />
        <span className="hidden sm:inline">Stop automation</span>
        <span className="sm:hidden">Stop</span>
      </Button>
      <D.Root open={open} onOpenChange={setOpen}>
        <D.Portal>
          <D.Overlay className="fixed inset-0 z-40 bg-ink/45" />
          <D.Content className="fixed top-1/2 left-1/2 z-50 w-[calc(100vw-2rem)] max-w-md -translate-x-1/2 -translate-y-1/2 rounded-md border border-alert bg-paper p-5">
            <D.Title className="font-display text-xl font-semibold">Stop all automation</D.Title>
            <D.Description className="mt-1 text-sm text-ink-2">
              Scheduled policies, e-mail sending and application submissions stop at once and stay stopped until you resume them. Drafts and documents are kept.
            </D.Description>
            <label htmlFor="stop-reason" className="mt-4 block text-sm font-semibold">
              Reason <span className="font-normal text-ink-2">(optional, recorded in the audit log)</span>
            </label>
            <Input id="stop-reason" value={reason} onChange={(e) => setReason(e.target.value)} maxLength={500} className="mt-1" />
            <div className="mt-5 flex flex-wrap justify-end gap-2">
              <Button variant="ghost" onClick={() => setOpen(false)}>
                Keep running
              </Button>
              <Button variant="stop" busy={act.isPending} onClick={() => act.mutate({ active: true, reason })} data-testid="emergency-stop-confirm">
                Stop automation now
              </Button>
            </div>
          </D.Content>
        </D.Portal>
      </D.Root>
    </>
  );
}

function StopBanner({ account }: { account: Rec }) {
  const act = useAct(() => api.post("/account/emergency-stop", { active: false, reason: "" }), { success: "Automation resumed." });
  return (
    <div role="alert" className="flex flex-wrap items-center justify-between gap-3 border-b border-alert bg-alert px-4 py-2 text-sm text-surface" data-testid="stop-banner">
      <p>
        <strong>Automation is stopped.</strong> Nothing is being sent or submitted
        {account.emergency_stop_at ? ` since ${fmtDateTime(account.emergency_stop_at)}` : ""}
        {account.emergency_stop_reason ? `. Reason: ${account.emergency_stop_reason}` : "."}
      </p>
      <ConfirmButton label="Resume automation" confirmLabel="Resume now" explain="Scheduled policies and approved sends will run again." onConfirm={() => act.mutate()} busy={act.isPending} variant="secondary" testId="resume-automation" />
    </div>
  );
}

/**
 * Listens for "something changed" messages. They carry ids only; the page refetches what it shows.
 * If the stream cannot be opened the app still works: queries refetch on focus and on a timer.
 */
function useLiveUpdates(enabled: boolean) {
  const qc = useQueryClient();
  const [connected, setConnected] = useState(false);
  useEffect(() => {
    if (!enabled) return;
    let stop = false;
    let timer: number | undefined;
    let pending: number | undefined;
    const ctrl = new AbortController();
    const refresh = () => {
      window.clearTimeout(pending);
      pending = window.setTimeout(() => void qc.invalidateQueries(), 400);
    };
    async function run() {
      try {
        const res = await fetch("/api/events", { headers: { accept: "text/event-stream" }, credentials: "same-origin", cache: "no-store", signal: ctrl.signal });
        if (res.status === 401 || res.status === 429 || !res.ok || !res.body) {
          setConnected(false);
          // signed out, or too many tabs: do not hammer the server
          if (!stop && res.status !== 401) timer = window.setTimeout(run, 60_000);
          return;
        }
        setConnected(true);
        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";
        for (;;) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          let cut: number;
          while ((cut = buffer.indexOf("\n\n")) >= 0) {
            const block = buffer.slice(0, cut);
            buffer = buffer.slice(cut + 2);
            const event = /^event: (.+)$/m.exec(block)?.[1];
            if (event && event !== "ready" && event !== "reconnect" && event !== "closed") refresh();
            if (event === "closed") stop = true;
          }
        }
      } catch {
        /* closed or unreachable: fall through to reconnect */
      }
      setConnected(false);
      if (!stop) timer = window.setTimeout(run, 3000);
    }
    void run();
    return () => {
      stop = true;
      ctrl.abort();
      window.clearTimeout(timer);
      window.clearTimeout(pending);
    };
  }, [enabled, qc]);
  return connected;
}

export function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const me = useMe();
  const signedIn = me.isSuccess;
  const account = useGet<Rec>("/account", undefined, { enabled: signedIn });
  const approvals = useGet<Rec[]>("/approvals", undefined, { enabled: signedIn, refetchInterval: 60_000 });
  const notes = useGet<Rec>("/notifications", { query: { limit: 1 } }, { enabled: signedIn, refetchInterval: 60_000 });
  const live = useLiveUpdates(signedIn);
  const [drawer, setDrawer] = useState(false);
  const main = useRef<HTMLElement>(null);

  useEffect(() => {
    if (me.isError && me.error.status === 401) {
      const next = window.location.pathname + window.location.search;
      router.replace(`/login?next=${encodeURIComponent(next)}`);
    }
  }, [me.isError, me.error, router]);

  useEffect(() => setDrawer(false), [pathname]);

  if (me.isPending || (me.isError && me.error.status === 401)) {
    return (
      <div className="mx-auto max-w-md px-6 py-24">
        <Skeleton lines={4} />
      </div>
    );
  }
  if (me.isError) {
    return (
      <div className="mx-auto max-w-xl px-6 py-24">
        <ErrorState error={me.error} onRetry={() => void me.refetch()} what="Your session" />
      </div>
    );
  }

  const pending = approvals.data?.length ?? 0;
  const unread = (notes.data?.unread as number | undefined) ?? 0;
  const stopped = Boolean(account.data?.emergency_stop ?? me.data.account.emergency_stop);
  const env = me.data.environment;

  return (
    <div className="min-h-dvh lg:grid lg:grid-cols-[248px_minmax(0,1fr)]">
      <a href="#main" className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-[70] focus:rounded-md focus:bg-surface focus:px-3 focus:py-2">
        Skip to content
      </a>
      <aside className="sticky top-0 hidden h-dvh flex-col gap-5 overflow-y-auto border-r border-rule bg-paper py-4 lg:flex" data-testid="nav-rail">
        <div className="px-3">
          <Brand />
        </div>
        <NavList />
        <p className="mt-auto px-3 text-xs text-ink-2" data-testid="environment-note">
          External actions: {env.external_actions}. {env.external_actions === "sandbox" ? "E-mail and submissions go to the bundled sandbox, never to real recipients." : env.external_actions === "disabled" ? "Nothing leaves this installation." : ""}
        </p>
      </aside>

      <div className="flex min-w-0 flex-col">
        {stopped && account.data ? <StopBanner account={account.data} /> : null}
        <header className="sticky top-0 z-30 flex h-14 items-center gap-2 border-b border-rule bg-paper/95 px-3 backdrop-blur sm:px-5">
          <D.Root open={drawer} onOpenChange={setDrawer}>
            <D.Trigger asChild>
              <Button variant="ghost" size="icon" className="lg:hidden" aria-label="Open navigation" data-testid="nav-open">
                <Menu size={20} aria-hidden />
              </Button>
            </D.Trigger>
            <D.Portal>
              <D.Overlay className="fixed inset-0 z-40 bg-ink/45 lg:hidden" />
              <D.Content className="fixed inset-y-0 left-0 z-50 flex w-72 max-w-[85vw] flex-col gap-4 overflow-y-auto border-r border-rule bg-paper py-4 lg:hidden" aria-describedby={undefined} data-testid="nav-drawer">
                <div className="flex items-center justify-between px-3">
                  <D.Title asChild>
                    <span>
                      <Brand />
                    </span>
                  </D.Title>
                  <D.Close className="rounded-sm p-1.5 text-ink-2 hover:bg-sunken" aria-label="Close navigation">
                    <X size={18} aria-hidden />
                  </D.Close>
                </div>
                <NavList onNavigate={() => setDrawer(false)} />
              </D.Content>
            </D.Portal>
          </D.Root>
          <div className="min-w-0 lg:hidden">
            <Brand compact />
          </div>
          <div className="ml-auto flex items-center gap-1 sm:gap-2">
            <span className="hidden items-center gap-1.5 text-xs text-ink-2 md:flex" title="Live updates from the server" data-testid="live-indicator">
              <span aria-hidden className={cn("h-2 w-2 rounded-full", live ? "bg-terrain" : "bg-rule")} />
              {live ? "Live updates on" : "Updates on refresh"}
            </span>
            <EmergencyStop active={stopped} />
            <Link
              href="/approvals"
              className={cn("inline-flex h-9 items-center gap-1.5 rounded-md border px-2.5 text-sm font-semibold no-underline hover:no-underline", pending > 0 ? "border-clearance text-clearance" : "border-transparent text-ink-2 hover:bg-sunken")}
              aria-label={pending === 1 ? "1 action waits for your approval" : `${pending} actions wait for your approval`}
              data-testid="approvals-link"
            >
              <ClipboardCheck size={17} aria-hidden />
              <span className="num" data-testid="approvals-count">
                {pending}
              </span>
            </Link>
            <Link
              href="/notifications"
              className="relative inline-flex h-9 items-center gap-1.5 rounded-md px-2.5 text-sm font-semibold text-ink-2 no-underline hover:bg-sunken hover:no-underline"
              aria-label={unread === 1 ? "1 unread notification" : `${unread} unread notifications`}
              data-testid="notifications-link"
            >
              <Bell size={17} aria-hidden />
              <span className="num">{unread}</span>
            </Link>
            <ThemeMenu />
            <AccountMenu me={me.data} />
          </div>
        </header>
        <main id="main" ref={main} tabIndex={-1} className="mx-auto w-full max-w-[1320px] flex-1 px-4 py-6 outline-none sm:px-6 lg:px-8">
          {children}
        </main>
      </div>
    </div>
  );
}
