import { useEffect, useState, type ReactNode } from "react";
import { LogOut, Menu, Truck, X } from "lucide-react";
import { api, session, signOut } from "../api";
import { FACILITIES, isReviewer, useFacility } from "../lib/facility";
import { cn } from "../lib/utils";
import { Button, Select } from "./ui";

export const NAV = [
  { href: "#/tower", label: "Control Tower" },
  { href: "#/escalations", label: "Exceptions" },
  { href: "#/conversations", label: "Driver chats" },
  { href: "#/scheduler", label: "Scheduler" },
  { href: "#/manage", label: "Manage" },
  { href: "#/phases", label: "Phases & Docs" },
] as const;

export function StaffShell({ hash, children }: { hash: string; children: ReactNode }) {
  const me = session()!.me;
  const [fid, setFid] = useFacility();
  const [open, setOpen] = useState(false);
  const [openCases, setOpenCases] = useState(0);
  const staff = me.role === "COORDINATOR" || me.role === "DEMO_ADMIN" || me.role === "REVIEWER";
  const canSwitch = me.role === "DEMO_ADMIN" || me.role === "REVIEWER";

  useEffect(() => {
    if (!staff) return;
    const load = () => api(`/api/coordinator/facilities/${fid}/cases`)
      .then((r) => setOpenCases(r.cases.filter((c: any) => c.status !== "RESOLVED").length)).catch(() => {});
    load(); const t = setInterval(load, 20000); return () => clearInterval(t);
  }, [fid, staff]);

  const active = (h: string) => hash.startsWith(h) || (h === "#/tower" && (hash === "#/coordinator" || hash === "#/tower"))
    || (h === "#/escalations" && hash.startsWith("#/desk"));
  const who = me.role === "WAREHOUSE" ? `Warehouse sandbox · ${me.facility_id}` : me.role === "DEMO_ADMIN" ? "Demo admin" : me.role === "REVIEWER" ? "Reviewer · read-only" : `Coordinator · ${me.facility_id}`;

  const links = (mobile: boolean) => NAV.map((n) => (
    <a key={n.href} href={n.href} onClick={() => setOpen(false)} aria-current={active(n.href) ? "page" : undefined}
      className={mobile
        ? cn("flex items-center justify-between border-b border-border/40 py-2.5 text-sm last:border-0", active(n.href) ? "font-semibold text-primary" : "text-muted-foreground")
        : cn("flex h-full items-center gap-2 px-3 text-xs font-medium tracking-wide transition-colors", active(n.href) ? "nav-rail-active text-foreground" : "text-muted-foreground hover:text-foreground")}>
      <span>{n.label}</span>
      {n.href === "#/escalations" && openCases > 0 && <span className="font-mono text-[10px] font-semibold text-destructive">[{openCases}]</span>}
    </a>
  ));

  return (
    <div className="flex min-h-screen flex-col bg-background text-foreground">
      <header className="sticky top-0 z-30 border-b bg-sidebar/95 backdrop-blur-md">
        <div className="mx-auto flex h-14 max-w-[1440px] items-center justify-between gap-4 px-4 sm:px-6 lg:px-8">
          <a href="#/tower" className="flex shrink-0 items-center gap-2.5">
            <span className="flex h-8 w-8 items-center justify-center rounded-md bg-primary text-primary-foreground"><Truck className="h-5 w-5" /></span>
            <span className="font-display text-2xl font-semibold">SetuHaul</span>
            <span className="hidden border-l pl-2.5 font-mono text-[10px] uppercase text-muted-foreground sm:inline">{staff ? FACILITIES[fid] ?? fid : "warehouse"}</span>
          </a>
          {staff && <nav className="hidden h-full items-center gap-0.5 xl:flex" aria-label="Sections">{links(false)}</nav>}
          <div className="hidden items-center gap-3 xl:flex">
            {canSwitch && (
              <Select aria-label="Facility" value={fid} onChange={(e) => setFid(e.target.value)} className="h-8 font-mono text-[11px]">
                {Object.entries(FACILITIES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
              </Select>
            )}
            <span className="font-mono text-[11px] text-muted-foreground" title={me.principal_id}>{who}</span>
            <Button size="sm" variant="outline" onClick={() => void signOut()}><LogOut className="h-3.5 w-3.5" /> Sign out</Button>
          </div>
          <Button variant="outline" size="icon" className="xl:hidden" onClick={() => setOpen((v) => !v)} aria-label="Toggle navigation menu">
            {open ? <X className="h-5 w-5" /> : <Menu className="h-5 w-5" />}
          </Button>
        </div>
        {open && (
          <nav className="border-t bg-sidebar px-4 py-2 xl:hidden" aria-label="Mobile navigation">
            {staff && links(true)}
            <div className="flex items-center justify-between gap-2 py-2.5">
              {canSwitch && (
                <Select aria-label="Facility (mobile)" value={fid} onChange={(e) => setFid(e.target.value)}>
                  {Object.entries(FACILITIES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
                </Select>
              )}
              <Button size="sm" variant="outline" onClick={() => void signOut()}><LogOut className="h-3.5 w-3.5" /> Sign out</Button>
            </div>
          </nav>
        )}
      </header>
      {isReviewer() && (
        <div className="border-b border-signal-pending-foreground/30 bg-signal-pending px-4 py-2 text-center text-xs text-signal-pending-foreground" role="note">
          <strong>Read-only reviewer access.</strong> You can explore every page and facility; actions that change data are disabled and refused by the server, so your visit never alters anyone's cases.
        </div>
      )}
      <main id="main" className="mx-auto w-full min-w-0 max-w-[1440px] flex-1 px-4 py-6 sm:px-6 lg:px-8">{children}</main>
    </div>
  );
}

export function DriverShell({ label, onSignOut, children }: { label: string; onSignOut: () => void; children: ReactNode }) {
  return (
    <div className="flex min-h-[100dvh] flex-col bg-background text-foreground">
      <header className="sticky top-0 z-30 border-b bg-sidebar/95 backdrop-blur-md">
        <div className="mx-auto flex h-14 max-w-3xl items-center justify-between gap-3 px-4">
          <div className="flex min-w-0 items-center gap-3">
            <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md bg-primary text-primary-foreground"><Truck className="h-5 w-5" /></span>
            <div className="min-w-0">
              <div className="text-xs font-semibold uppercase leading-none tracking-[0.2em]">SetuHaul Driver</div>
              <div className="mt-1 truncate font-mono text-[11px] text-muted-foreground">{label}</div>
            </div>
          </div>
          <Button size="sm" variant="outline" onClick={onSignOut} aria-label="Sign out of the driver app"><LogOut className="h-3.5 w-3.5" /> Sign out</Button>
        </div>
      </header>
      <main id="main" className="mx-auto flex w-full max-w-3xl flex-1 flex-col px-3 py-4 sm:px-4">{children}</main>
    </div>
  );
}
