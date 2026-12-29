"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useRef, useState, type ReactNode } from "react";

import { useAgentSession } from "@/lib/agentSession";
import { recheckConnections, useConnectionTotals } from "@/lib/connections";
import { faceOf } from "@/lib/face";
import { formatNumber, formatPercent, formatWhen } from "@/lib/format";
import { modelFor, useModelStatus } from "@/lib/health";
import { useMailbox } from "@/lib/mailbox";
import { isCurrent, PAGES, type NavPage } from "@/lib/pages";
import { groupTurns } from "@/lib/turns";

import { IconButton } from "./Button";
import { MenuIcon, WarningIcon } from "./icons";
import { Qutie, type Face } from "./Qutie";
import { Sheet } from "./Sheet";
import { Toaster } from "./Toast";
import { Wordmark } from "./Wordmark";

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
  const face = useFace();

  // After a page change, focus moves to the new page's heading, so a screen
  // reader starts there and the next Tab continues from it. Not on first load.
  const shown = useRef(pathname);
  useEffect(() => {
    if (shown.current !== pathname) {
      shown.current = pathname;
      document.querySelector<HTMLElement>("#main h1")?.focus();
    }
  }, [pathname]);

  // Reading a page connects to nothing, but the count can have changed since the last one.
  useEffect(recheckConnections, [pathname]);

  return (
    <div className="shell">
      <a href="#main" className="skip-link">
        Skip to content
      </a>

      <header className="topbar on-post">
        <Link href="/" className="wordmark">
          <Wordmark face={face} />
        </Link>
        <IconButton
          icon={MenuIcon}
          label="Menu"
          aria-haspopup="dialog"
          aria-expanded={menuOpen}
          onClick={() => setMenuOpen(true)}
        />
      </header>

      <nav className="rail on-post" aria-label="Pages">
        <Link href="/" className="wordmark">
          <Wordmark face={face} />
        </Link>
        <NavList pages={MAIN} pathname={pathname} face={face} />
        <div className="rail-foot">
          <NavList pages={FOOT} pathname={pathname} face={face} />
          <Status />
        </div>
      </nav>

      {children}

      {MAIN.length >= 2 ? (
        <nav className="bottombar on-post" aria-label="Inbox pages">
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
          <NavList pages={MAIN} pathname={pathname} face={face} onNavigate={() => setMenuOpen(false)} />
          <NavList pages={FOOT} pathname={pathname} face={face} onNavigate={() => setMenuOpen(false)} />
        </nav>
        <Status onNavigate={() => setMenuOpen(false)} />
      </Sheet>
      <Toaster />
    </div>
  );
}

/** What Qutie's face shows, on every page: a message can still be answered behind this one. */
function useFace(): Face {
  const models = useModelStatus();
  const { events, isStreaming } = useAgentSession();
  return faceOf(models, groupTurns(events).at(-1), isStreaming);
}

function NavList({
  pages,
  pathname,
  face,
  onNavigate
}: {
  pages: NavPage[];
  pathname: string;
  face: Face;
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
            {page.qutie ? <Qutie face={face} small /> : <page.icon />}
            <span>{page.label}</span>
          </Link>
        </li>
      ))}
    </ul>
  );
}

/** What Quietpost reads, what answers for it, and what left the computer. */
function Status({ onNavigate }: { onNavigate?: () => void }) {
  return (
    <div className="status-lines">
      <MailboxLine />
      <ModelLine />
      <ConnectionsLine onNavigate={onNavigate} />
    </div>
  );
}

/** How many connections left this computer since midnight. */
function ConnectionsLine({ onNavigate }: { onNavigate?: () => void }) {
  const totals = useConnectionTotals();
  return (
    <p className="model-line">
      <span className="model-line-label">Left this computer</span>
      <span className="model-line-value">
        <Link href="/trust" onClick={onNavigate}>
          {totals === null
            ? "See the record"
            : `${totals.today === 0 ? "No" : formatNumber(totals.today)} ${totals.today === 1 ? "connection" : "connections"} today`}
        </Link>
      </span>
    </p>
  );
}

/** The mailbox in use, and when it was read. */
function MailboxLine() {
  const status = useMailbox();
  let value: ReactNode = null;
  if (status.state === "known") {
    const { mailbox } = status;
    if (mailbox.state === "empty") {
      value = "None read yet";
    } else if (mailbox.state === "reading") {
      value = `Reading, ${formatPercent(mailbox.read_bytes, mailbox.total_bytes)}`;
    } else {
      const read = mailbox.read_at ? `, read ${formatWhen(mailbox.read_at)}` : "";
      value = (
        <span>
          {mailbox.demo ? "Demo" : <span className="mono">{mailbox.file}</span>}
          {read}
        </span>
      );
    }
  } else if (status.state === "unreachable") {
    value = "Quietpost isn't answering";
  }
  return (
    <p className="model-line">
      <span className="model-line-label">Mailbox</span>
      <span className="model-line-value">{value}</span>
    </p>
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
