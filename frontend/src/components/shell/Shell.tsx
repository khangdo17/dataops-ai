"use client";

import * as Dialog from "@radix-ui/react-dialog";
import { Activity, Menu, PanelLeft, SunMoon, X } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useState, type ReactNode } from "react";
import { toggleRail, toggleTheme } from "./prefs";

export interface NavItem {
  href: string;
  label: string;
  icon: ReactNode;
  /** Leave the app with a full page load (the demo never restores a session). */
  external?: boolean;
}

export interface NavGroup {
  label?: string;
  items: NavItem[];
}

export interface Crumb {
  label: string;
  href?: string;
}

function SideNav({
  groups,
  footer,
  onNavigate,
}: {
  groups: NavGroup[];
  footer: NavItem[];
  onNavigate?: () => void;
}) {
  const path = usePathname();
  // "/demo" must not light up on every scenario below it
  const current = (href: string) =>
    path === href || (href !== "/demo" && path?.startsWith(`${href}/`)) ? "page" : undefined;
  const link = (item: NavItem) =>
    item.external ? (
      <a key={item.href} href={item.href} className="side-link" title={item.label}>
        {item.icon}
        <span>{item.label}</span>
      </a>
    ) : (
      <Link
        key={item.href}
        href={item.href}
        className="side-link"
        aria-current={current(item.href)}
        title={item.label}
        onClick={onNavigate}
      >
        {item.icon}
        <span>{item.label}</span>
      </Link>
    );
  return (
    <div className="side">
      <nav aria-label="Primary" className="side-nav">
        {groups.map((g) => (
          <div key={g.label ?? "main"} className="contents">
            {g.label && <p className="side-label">{g.label}</p>}
            {g.items.map(link)}
          </div>
        ))}
      </nav>
      <div className="side-foot">
        {footer.map(link)}
        <button type="button" className="side-link" onClick={toggleTheme}>
          <SunMoon size={16} aria-hidden="true" />
          <span>Switch theme</span>
        </button>
      </div>
    </div>
  );
}

function Brand() {
  return (
    <span className="brand">
      <Activity size={16} strokeWidth={2.5} aria-hidden="true" />
      <span className="brand-name">DataOps AI</span>
    </span>
  );
}

export function Shell({
  groups,
  footer = [],
  crumbs,
  account,
  children,
}: {
  groups: NavGroup[];
  footer?: NavItem[];
  crumbs?: Crumb[];
  /** Right side of the top bar: the account menu, or demo links. */
  account?: ReactNode;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  return (
    <div className="shell">
      <a className="skip" href="#main">
        Skip to content
      </a>
      <aside className="rail">
        <div className="side-head">
          <Brand />
          <button type="button" className="ghost icon" onClick={toggleRail} aria-label="Collapse or expand sidebar">
            <PanelLeft size={16} aria-hidden="true" />
          </button>
        </div>
        <SideNav groups={groups} footer={footer} />
      </aside>
      <div className="content">
        <header className="topbar">
          <Dialog.Root open={open} onOpenChange={setOpen}>
            <Dialog.Trigger asChild>
              <button type="button" className="ghost icon menu-button" aria-label="Open navigation">
                <Menu size={18} aria-hidden="true" />
              </button>
            </Dialog.Trigger>
            <Dialog.Portal>
              <Dialog.Overlay className="drawer-overlay" />
              <Dialog.Content className="drawer" aria-describedby={undefined}>
                <Dialog.Title className="sr-only">Navigation</Dialog.Title>
                <div className="side-head">
                  <Brand />
                  <Dialog.Close asChild>
                    <button type="button" className="ghost icon" aria-label="Close navigation">
                      <X size={16} aria-hidden="true" />
                    </button>
                  </Dialog.Close>
                </div>
                <SideNav groups={groups} footer={footer} onNavigate={() => setOpen(false)} />
              </Dialog.Content>
            </Dialog.Portal>
          </Dialog.Root>
          {crumbs && (
            <ol className="crumbs" aria-label="Breadcrumb">
              {crumbs.map((c) => (
                <li key={c.label}>{c.href ? <Link href={c.href}>{c.label}</Link> : c.label}</li>
              ))}
            </ol>
          )}
          <div className="topbar-end">{account}</div>
        </header>
        <main className="page" id="main" tabIndex={-1}>{children}</main>
      </div>
    </div>
  );
}
