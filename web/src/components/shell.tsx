import { createContext, useContext, type ReactNode } from "react";
import { Link, NavLink, useLocation } from "react-router-dom";
import { motion } from "motion/react";
import { useQuery } from "@tanstack/react-query";
import { Activity, ArrowLeftRight, ArrowUpRight, BarChart3, Banknote, CalendarClock, CheckCircle2, ClipboardList, Home, LayoutGrid, List, LogOut, Moon, RefreshCw, Scale, Settings, Sun, Users, Wallet } from "lucide-react";
import { cx, Mark } from "./ui";
import { toggleTheme } from "../lib/theme";
import { api, type MyRequest, type User } from "../lib/api";
import { ease } from "../lib/motion";
import { useThemeName } from "../lib/useTheme";

export type AuthCtx = { user: User; signOut: () => void };
export const Auth = createContext<AuthCtx | null>(null);
export const useAuth = () => useContext(Auth)!;

type Item = { to: string; icon: ReactNode; label: string; count?: number };

export function ThemeButton({ className }: { className?: string }) {
  const theme = useThemeName();
  return (
    <button type="button" onClick={(e) => toggleTheme(e)} aria-label={theme === "dark" ? "Switch to light theme" : "Switch to dark theme"}
      className={cx("size-10 rounded-md border border-line bg-surface grid place-items-center text-ink-2 hover:bg-surface-2 hover:text-ink transition-colors", className)}>
      {theme === "dark" ? <Sun size={18} /> : <Moon size={18} />}
    </button>
  );
}

function NavItem({ it, end }: { it: Item; end?: boolean }) {
  return (
    <NavLink to={it.to} end={end} className={({ isActive }) => cx("relative flex items-center gap-3 h-10 px-3 rounded-sm text-sm font-medium transition-colors max-[1100px]:justify-center max-[1100px]:px-0 max-[1100px]:size-12 max-[1100px]:mx-auto",
      isActive ? "text-primary" : "text-ink-2 hover:bg-surface-2 hover:text-ink")} title={it.label}>
      {({ isActive }) => (
        <>
          {isActive && <motion.span layoutId="nav-pill" className="absolute inset-0 rounded-sm bg-primary-soft" transition={{ type: "spring", stiffness: 420, damping: 32 }} />}
          <span className="relative">{it.icon}</span>
          <span className="relative max-[1100px]:sr-only">{it.label}</span>
          {!!it.count && <span className={cx("relative ml-auto text-xs font-semibold max-[1100px]:absolute max-[1100px]:-top-0.5 max-[1100px]:-right-0.5 max-[1100px]:bg-primary max-[1100px]:text-on-primary max-[1100px]:rounded-full max-[1100px]:px-1.5", isActive ? "text-primary" : "text-ink-2")}>{it.count}</span>}
        </>
      )}
    </NavLink>
  );
}

function useCustomerCounts() {
  const q = useQuery({ queryKey: ["me", "requests"], queryFn: () => api.get<MyRequest[]>("/me/requests"), staleTime: 30_000 });
  return (q.data ?? []).filter((r) => r.status === "PENDING").length;
}
function useAdminCounts() {
  const q = useQuery({ queryKey: ["admin", "overview", 7], queryFn: () => api.get<{ totals: { pending_requests: number; pending_transfers: number } }>("/admin/overview?days=7"), staleTime: 30_000 });
  return q.data?.totals ?? { pending_requests: 0, pending_transfers: 0 };
}

export function AppShell({ children }: { children: ReactNode }) {
  const { user, signOut } = useAuth();
  const admin = user.role === "ADMIN";
  return admin ? <AdminShell user={user} signOut={signOut}>{children}</AdminShell> : <CustomerShell user={user} signOut={signOut}>{children}</CustomerShell>;
}

function Frame({ nav, user, signOut, children, primary, bottom }: { nav: ReactNode; user: User; signOut: () => void; children: ReactNode; primary?: ReactNode; bottom?: ReactNode }) {
  const loc = useLocation();
  const initials = user.full_name.split(" ").map((w) => w[0]).slice(0, 2).join("").toUpperCase();
  return (
    <div className="min-h-screen flex">
      <a href="#main" className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-[70] bg-surface px-3 py-2 rounded-sm">Skip to content</a>
      <nav aria-label="Main" className="sticky top-0 h-[100vh] max-h-[100vh] min-h-0 w-[248px] max-[1100px]:w-[76px] shrink-0 overflow-y-auto overscroll-y-contain bg-surface border-r border-line px-4 max-[1100px]:px-3 py-5 flex flex-col gap-1 max-md:hidden transition-colors duration-300">
        <Link to="/" className="flex items-center gap-2.5 px-2 pb-5 max-[1100px]:justify-center max-[1100px]:px-0 font-semibold text-base tracking-[-0.01em]"><Mark /><span className="max-[1100px]:sr-only">TransacX</span></Link>
        {primary}
        {nav}
        <div className="flex-1" />
        <div className="flex items-center gap-2.5 p-2.5 rounded-md border border-line max-[1100px]:border-0 max-[1100px]:p-0 max-[1100px]:flex-col">
          <span className="size-[34px] rounded-full grid place-items-center text-xs font-semibold bg-surface-2 text-ink-2 shrink-0" aria-hidden="true">{initials}</span>
          <div className="min-w-0 flex-1 max-[1100px]:sr-only"><div className="text-sm/[18px] font-semibold truncate">{user.full_name}</div><div className="text-xs text-ink-3">{user.role === "ADMIN" ? "Administrator" : "Customer"}</div></div>
          <button type="button" onClick={signOut} aria-label="Sign out" className="size-8 grid place-items-center rounded-sm text-ink-3 hover:bg-surface-2 hover:text-ink"><LogOut size={16} /></button>
        </div>
      </nav>
      <div className="flex-1 min-w-0 flex flex-col">
        <header className="flex items-center gap-3 px-8 py-4 max-md:px-4 max-md:py-3">
          <Link to="/" className="hidden max-md:flex items-center gap-2.5 font-semibold"><Mark />TransacX</Link>
          <div className="flex-1" />
          <ThemeButton />
          <button type="button" onClick={signOut} aria-label="Sign out" className="hidden max-md:grid size-10 rounded-md border border-line bg-surface place-items-center text-ink-2"><LogOut size={18} /></button>
        </header>
        <motion.main id="main" key={loc.pathname} initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0, transition: { duration: 0.32, ease: ease.out } }}
          className="px-8 pb-12 max-md:px-4 max-md:pb-28 w-full max-w-[1184px]">
          {children}
        </motion.main>
      </div>
      {bottom}
    </div>
  );
}

function CustomerShell({ user, signOut, children }: { user: User; signOut: () => void; children: ReactNode }) {
  const pending = useCustomerCounts();
  const items: Item[] = [
    { to: "/", icon: <Home size={20} />, label: "Home" },
    { to: "/accounts", icon: <Wallet size={20} />, label: "Accounts" },
    { to: "/activity", icon: <ArrowLeftRight size={20} />, label: "Activity" },
    { to: "/requests", icon: <ClipboardList size={20} />, label: "Requests", count: pending },
    { to: "/scheduled", icon: <CalendarClock size={20} />, label: "Scheduled" },
  ];
  const nav = <>{items.map((it) => <NavItem key={it.to} it={it} end={it.to === "/"} />)}</>;
  const primary = (
    <Link to="/send" className="mb-3 inline-flex items-center justify-center gap-2 h-11 rounded-md bg-primary text-on-primary font-semibold text-sm hover:bg-primary-hover hover:shadow-primary-glow transition-[background-color,box-shadow] max-[1100px]:size-12 max-[1100px]:mx-auto" aria-label="Send money">
      <ArrowUpRight size={18} /><span className="max-[1100px]:sr-only">Send money</span>
    </Link>
  );
  const bottom = (
    <nav aria-label="Tabs" className="hidden max-md:flex fixed inset-x-0 bottom-0 z-30 bg-surface border-t border-line px-2 pt-2 pb-[18px] justify-around items-end">
      {[items[0], items[1]].map((it) => <Tab key={it.to} it={it} />)}
      <Link to="/send" aria-label="Send money" className="-mt-6 size-[52px] rounded-[18px] bg-primary text-on-primary grid place-items-center shadow-primary-glow"><ArrowUpRight size={22} strokeWidth={2} /></Link>
      {[items[2], items[3]].map((it) => <Tab key={it.to} it={it} />)}
    </nav>
  );
  return <Frame nav={nav} user={user} signOut={signOut} primary={primary} bottom={bottom}>{children}</Frame>;
}

function Tab({ it }: { it: Item }) {
  return (
    <NavLink to={it.to} end={it.to === "/" || it.to === "/admin"} className={({ isActive }) => cx("flex flex-col items-center gap-1 text-[11px] font-medium min-w-14", isActive ? "text-primary" : "text-ink-3")}>
      {it.icon}<span>{it.label}</span>
    </NavLink>
  );
}

function AdminShell({ user, signOut, children }: { user: User; signOut: () => void; children: ReactNode }) {
  const c = useAdminCounts();
  const groups: [string, Item[]][] = [
    ["Today", [
      { to: "/admin", icon: <LayoutGrid size={20} />, label: "Overview" },
      { to: "/admin/approvals", icon: <CheckCircle2 size={20} />, label: "Approvals", count: c.pending_requests },
      { to: "/admin/cash", icon: <Banknote size={20} />, label: "Cash desk" },
      { to: "/admin/settlement", icon: <RefreshCw size={20} />, label: "Settlement", count: c.pending_transfers },
    ]],
    ["Records", [
      { to: "/admin/transactions", icon: <List size={20} />, label: "Transactions" },
      { to: "/admin/customers", icon: <Users size={20} />, label: "Customers" },
      { to: "/admin/accounts", icon: <Wallet size={20} />, label: "Accounts" },
      { to: "/admin/scheduled", icon: <CalendarClock size={20} />, label: "Scheduled" },
    ]],
    ["Checks", [
      { to: "/admin/reconciliation", icon: <Scale size={20} />, label: "Reconciliation" },
      { to: "/admin/reports", icon: <BarChart3 size={20} />, label: "Reports" },
      { to: "/admin/activity", icon: <Activity size={20} />, label: "Activity" },
      { to: "/admin/settings", icon: <Settings size={20} />, label: "Settings" },
    ]],
  ];
  const nav = groups.map(([g, its]) => (
    <div key={g} className="flex flex-col gap-1">
      <div className="text-xs font-medium text-ink-3 px-3 pt-4 pb-1.5 max-[1100px]:sr-only">{g}</div>
      {its.map((it) => <NavItem key={it.to} it={it} end={it.to === "/admin"} />)}
    </div>
  ));
  const bottom = (
    <nav aria-label="Tabs" className="hidden max-md:flex fixed inset-x-0 bottom-0 z-30 bg-surface border-t border-line px-1 pt-2 pb-[18px] justify-around">
      {[groups[0][1][0], groups[0][1][1], groups[0][1][2], groups[0][1][3], groups[1][1][0]].map((it) => <Tab key={it.to} it={it} />)}
    </nav>
  );
  return <Frame nav={<>{nav}</>} user={user} signOut={signOut} bottom={bottom}>{children}</Frame>;
}
