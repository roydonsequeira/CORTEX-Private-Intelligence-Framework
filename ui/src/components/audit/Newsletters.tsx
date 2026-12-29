import { formatMonth, formatNumber } from "@/lib/format";
import type { Newsletters } from "@/lib/mail";
import { count } from "@/lib/turns";
import type { Loaded } from "@/lib/useSection";

import { MOST, Piles } from "../art";
import { OutsideText } from "../OutsideText";
import { AuditSection, Figure, Nothing, Shown, SourceMark } from "./parts";

/** Mailing lists whose emails were never opened. */
export function NewslettersSection({ loaded }: { loaded: Loaded<Newsletters> }) {
  return (
    <AuditSection
      id="newsletters"
      title="Newsletters you never open"
      spot="honey"
      loaded={loaded}
      intro={({ lists, opens_known, never_opened }) =>
        lists > 0 && opens_known ? (
          <p className="method">
            {formatNumber(never_opened.length)} of the {count(lists, "mailing list", "mailing lists")} that write to you.
            Gmail has every email from them as unread. To leave one, use the unsubscribe link in your mail app.
          </p>
        ) : null
      }
      picture={({ never_opened }) =>
        never_opened.length > 0
          ? {
              art: <Piles sizes={never_opened.map((item) => item.messages)} />,
              legend: (
                <>
                  Each pile is one newsletter
                  {never_opened.length > MOST.piles ? `, for the ${MOST.piles} that write most` : ""}. The more it has sent
                  you, the higher the pile.
                </>
              )
            }
          : null
      }
    >
      {({ lists, opens_known, never_opened }) => {
        if (lists === 0) {
          return <Nothing>No mailing list writes to you in this mailbox.</Nothing>;
        }
        if (!opens_known) {
          return (
            <Nothing>
              {count(lists, "mailing list writes", "mailing lists write")} to you, but nothing in this mailbox says which
              emails you opened. Gmail&rsquo;s export says it, when the account is in English.
            </Nothing>
          );
        }
        return never_opened.length === 0 ? (
          <Nothing>You have opened something from every one of them.</Nothing>
        ) : (
          <Shown items={never_opened} what="newsletters">
            {(shown) => (
              <ul className="rows">
                {shown.map((item) => (
                  <li key={item.address} className="row">
                    <OutsideText name={item.name} address={item.address} />
                    <div className="cell">
                      <Figure value={formatNumber(item.messages)} unit={item.messages === 1 ? "email" : "emails"} />
                      <p className="cell-note">since {formatMonth(item.first)}</p>
                    </div>
                    <div className="row-end">
                      <SourceMark id={item.message_id} date={item.last} what="newest issue" />
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </Shown>
        );
      }}
    </AuditSection>
  );
}
