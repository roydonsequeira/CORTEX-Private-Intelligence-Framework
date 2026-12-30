import type { ReactNode } from "react";

import type { Risky, RiskReason, RiskySender } from "@/lib/mail";
import { count } from "@/lib/turns";
import type { Loaded } from "@/lib/useSection";

import { MOST, Rings } from "../art";
import { OutsideText, Reasons } from "../OutsideText";
import { AuditSection, Nothing, Shown, SourceMark } from "./parts";

/** One reason in a few words, for a row. */
function shortReason(reason: RiskReason, imitates: string): ReactNode {
  const other = <span className="mono">{imitates}</span>;
  switch (reason) {
    case "lookalike-domain":
      return imitates ? <>Looks like {other}</> : "Its domain mixes letters of two alphabets";
    case "failed-sender-check":
      return "Failed the sender check for its own domain (DMARC)";
    case "forged-results":
      return "Arrived with a sender check that your server didn't write";
    case "owner-in-name":
      return "Shows your own address or domain as its name";
    case "ai-text":
      return "Gives orders to an AI assistant";
    case "copied-name":
      return imitates.includes("@") ? <>You know this name at {other}</> : "Uses the name of someone you write to";
  }
}

/** Senders whose mail fails a check, and known names at new addresses. */
export function RiskySection({ loaded }: { loaded: Loaded<Risky> }) {
  return (
    <AuditSection
      id="risky"
      title="Senders that look risky"
      spot="blush"
      loaded={loaded}
      intro={() => (
        <p className="method">
          Each one fails a check that needs no model: who really sent it, whether its domain imitates one you know, or
          whether its text is aimed at an AI. Passing them all doesn&rsquo;t make a sender safe. Mail in Spam and Trash
          isn&rsquo;t listed.
        </p>
      )}
      picture={({ senders }) =>
        senders.length > 0
          ? {
              art: <Rings count={senders.length} />,
              legend: (
                <>
                  Each disc is one sender{senders.length > MOST.rings ? `, for the first ${MOST.rings}` : ""}. It has the
                  same rings twice, a little apart: nearly the same is what to look out for.
                </>
              )
            }
          : null
      }
    >
      {({ senders, new_addresses }) => (
        <>
          {senders.length === 0 ? (
            <Nothing>No sender fails a check.</Nothing>
          ) : (
            <Shown items={senders} what="senders">
              {(shown) => <Rows senders={shown} />}
            </Shown>
          )}
          {new_addresses.length > 0 ? (
            <div className="subsection">
              <h3 className="sub-title">New addresses for names you know</h3>
              <p className="method">
                Most often this is the same person writing from somewhere else. Ask them another way before you send money
                or a code.
              </p>
              <Shown items={new_addresses} what="new addresses">
                {(shown) => <Rows senders={shown} />}
              </Shown>
            </div>
          ) : null}
        </>
      )}
    </AuditSection>
  );
}

function Rows({ senders }: { senders: RiskySender[] }) {
  return (
    <ul className="rows rows-risky">
      {senders.map((sender) => (
        <li key={sender.from_addr} className="row">
          <OutsideText
            name={sender.from_name}
            address={sender.from_addr}
            confusable={sender.marked}
            subject={sender.subject || undefined}
          />
          <Reasons items={sender.reasons.map((reason) => shortReason(reason, sender.imitates))} />
          <div className="row-end">
            <SourceMark id={sender.message_id} date={sender.date} />
            {sender.messages > 1 ? <p className="cell-note">{count(sender.messages, "email", "emails")}</p> : null}
          </div>
        </li>
      ))}
    </ul>
  );
}
