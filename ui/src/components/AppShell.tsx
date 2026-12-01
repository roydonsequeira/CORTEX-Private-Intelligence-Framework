"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useRef, useState, type ReactNode } from "react";

import { modelFor, useModelStatus } from "@/lib/health";
import { isCurrent, PAGES, type NavPage } from "@/lib/pages";

import { IconButton } from "./Button";
import { MenuIcon, WarningIcon } from "./icons";
import { Sheet } from "./Sheet";

const MAIN = PAGES.filter((page) => page.group === "main");
const FOOT = PAGES.filter((page) => page.group === "foot");

/**
 * The frame around every page: a rail at 1024 px and wider; below that, a top
 * bar with a menu, and a bottom bar once there are inbox pages to switch
 * between. Each page renders its own <main id="main"> with one h1.
 */
export function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const [menuOpen, setMenuOpen] = useState(false);

  // After a page change, focus moves to the new page's heading, so a screen
  // reader starts there and the next Tab continues from it. Not on first load.
  const shown = useRef(pathname);
  useEffect(() => {
    if (shown.current !== pathname) {
      shown.current = pathname;
      document.querySelector<HTMLElement>("#main h1")?.focus();
    }
  }, [pathname]);

  return (
    <div className="shell">
      <a href="#main" className="skip-link">
        Skip to content
      </a>

      <header className="topbar">
        <Link href="/" className="wordmark">
          Quietpost
        </Link>
        <IconButton
          icon={MenuIcon}
          label="Menu"
          aria-haspopup="dialog"
          aria-expanded={menuOpen}
          onClick={() => setMenuOpen(true)}
        />
      </header>

      <nav className="rail" aria-label="Pages">
        <Link href="/" className="wordmark">
          Quietpost
        </Link>
        <NavList pages={MAIN} pathname={pathname} />
        <div className="rail-foot">
          <NavList pages={FOOT} pathname={pathname} />
          <ModelLine />
        </div>
      </nav>

      {children}

      {MAIN.length >= 2 ? (
        <nav className="bottombar" aria-label="Inbox pages">
          <ul>
            {MAIN.map((page) => (
              <li key={page.href}>
                <Link
                  href={page.href}
                  className="tab"
                  aria-current={isCurrent(page, pathname) ? "page" : undefined}
                >
                  <page.icon />
                  <span>{page.label}</span>
                </Link>
              </li>
            ))}
          </ul>
        </nav>
      ) : null}

      <Sheet open={menuOpen} label="Menu" title="Quietpost" onClose={() => setMenuOpen(false)}>
        <nav className="menu-nav" aria-label="Pages">
          <NavList pages={MAIN} pathname={pathname} onNavigate={() => setMenuOpen(false)} />
          <NavList pages={FOOT} pathname={pathname} onNavigate={() => setMenuOpen(false)} />
        </nav>
        <ModelLine />
      </Sheet>
    </div>
  );
}

function NavList({
  pages,
  pathname,
  onNavigate
}: {
  pages: NavPage[];
  pathname: string;
  onNavigate?: () => void;
}) {
  if (pages.length === 0) {
    return null;
  }
  return (
    <ul className="nav-list">
      {pages.map((page) => (
        <li key={page.href}>
          <Link
            href={page.href}
            className="nav-link"
            aria-current={isCurrent(page, pathname) ? "page" : undefined}
            onClick={onNavigate}
          >
            <page.icon />
            <span>{page.label}</span>
          </Link>
        </li>
      ))}
    </ul>
  );
}

/** The model in use, or why there is none. Asked once when the page loads. */
function ModelLine() {
  const status = useModelStatus();
  let value: ReactNode = null;
  if (status.state === "unreachable") {
    value = "Quietpost isn't answering";
  } else if (status.state === "known") {
    const model = modelFor(status, "FAST");
    if (!status.health.model_server) {
      value = "None running";
    } else if (model && status.health.missing_models.includes(model)) {
      value = (
        <>
          <WarningIcon />
          <span>
            <span className="mono">{model}</span> isn&rsquo;t on the model server
          </span>
        </>
      );
    } else if (model) {
      value = <span className="mono">{model}</span>;
    }
  }
  return (
    <p className="model-line">
      <span className="model-line-label">Model</span>
      <span className="model-line-value">{value}</span>
    </p>
  );
}
