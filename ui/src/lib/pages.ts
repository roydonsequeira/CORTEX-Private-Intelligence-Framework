import { AgentIcon, AuditIcon, TrustIcon, type IconComponent } from "@/components/icons";

export interface NavPage {
  href: string;
  label: string;
  icon: IconComponent;
  /** main: the inbox pages, in the rail and the bottom bar. foot: the foot of the rail. */
  group: "main" | "foot";
  /** Other paths that show this page. */
  alsoAt?: string[];
  /** Shows Qutie, with the face it has now, instead of an icon. */
  qutie?: boolean;
}

// Only pages that exist are listed. Today and Ask join "main" as each is
// built, and Settings joins "foot" (docs/design/ui.md).
export const PAGES: NavPage[] = [
  { href: "/audit", label: "Audit", icon: AuditIcon, group: "main" },
  { href: "/trust", label: "Trust", icon: TrustIcon, group: "main" },
  // The tool-using agent never sees mail (ADR-006), so it sits apart from the inbox pages.
  { href: "/agent", label: "Qutie", icon: AgentIcon, group: "foot", alsoAt: ["/"], qutie: true }
];

export function isCurrent(page: NavPage, pathname: string): boolean {
  return page.href === pathname || Boolean(page.alsoAt?.includes(pathname));
}
