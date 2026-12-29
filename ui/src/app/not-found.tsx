import type { Metadata } from "next";
import Link from "next/link";

export const metadata: Metadata = { title: "No page here" };

export default function NotFound() {
  return (
    <main id="main" className="not-found on-post">
      <h1 className="page-title">No page here</h1>
      <p className="method">Quietpost has no page at this address.</p>
      <p>
        <Link href="/">Open Quietpost</Link>
      </p>
    </main>
  );
}
