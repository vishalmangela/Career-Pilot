import {
  Activity, Bot, BriefcaseBusiness, CalendarClock, ChartColumn, CircleDollarSign, ClipboardCheck, Compass, Cpu, FileText,
  GitBranch, Inbox, KanbanSquare, LayoutDashboard, Mail, PlugZap, ScrollText, Settings, ShieldCheck, UserRound, Wallet, Workflow,
  type LucideIcon,
} from "lucide-react";

export type NavItem = { href: string; label: string; icon: LucideIcon; match?: string[] };
export type NavGroup = { label: string; items: NavItem[] };

/** Navigation grouped the way the work flows: who you are, what you look for, what you send, what follows. */
export const NAV: NavGroup[] = [
  {
    label: "Overview",
    items: [
      { href: "/", label: "Dashboard", icon: LayoutDashboard },
      { href: "/assistant", label: "AI assistant", icon: Compass },
    ],
  },
  { label: "Candidate", items: [{ href: "/profile", label: "Profile and evidence", icon: UserRound }] },
  { label: "Search", items: [{ href: "/jobs", label: "Discovery and saved jobs", icon: BriefcaseBusiness }] },
  {
    label: "Documents",
    items: [
      { href: "/studio", label: "Resume and ATS studio", icon: FileText },
      { href: "/letters", label: "Letters", icon: Mail },
    ],
  },
  {
    label: "Pipeline",
    items: [
      { href: "/applications", label: "Applications", icon: KanbanSquare },
      { href: "/approvals", label: "Approvals", icon: ClipboardCheck },
      { href: "/inbox", label: "CRM and inbox", icon: Inbox },
    ],
  },
  {
    label: "Interviews",
    items: [
      { href: "/interviews", label: "Interview calendar and coach", icon: CalendarClock, match: ["/interviews", "/interview"] },
      { href: "/salary", label: "Salary and skills", icon: CircleDollarSign },
    ],
  },
  {
    label: "Automation",
    items: [
      { href: "/agents", label: "Agents", icon: Bot },
      { href: "/workflows", label: "Workflows", icon: Workflow },
      { href: "/policies", label: "Policies", icon: GitBranch },
    ],
  },
  {
    label: "Platform",
    items: [
      { href: "/providers", label: "Providers", icon: Cpu },
      { href: "/costs", label: "Costs", icon: Wallet },
      { href: "/integrations", label: "Integrations", icon: PlugZap },
    ],
  },
  {
    label: "Records",
    items: [
      { href: "/reports", label: "Reports", icon: ChartColumn },
      { href: "/audit", label: "Audit", icon: ScrollText },
      { href: "/settings", label: "Settings", icon: Settings },
    ],
  },
];

export const EXTRA_TITLES: Record<string, string> = { "/notifications": "Notifications" };

export function isActive(pathname: string, item: NavItem): boolean {
  if (item.href === "/") return pathname === "/";
  return (item.match ?? [item.href]).some((p) => pathname === p || pathname.startsWith(`${p}/`));
}

export function titleFor(pathname: string): string {
  for (const g of NAV) for (const i of g.items) if (isActive(pathname, i)) return i.label;
  return EXTRA_TITLES[pathname] ?? "CareerPilot";
}

export { Activity, ShieldCheck };
