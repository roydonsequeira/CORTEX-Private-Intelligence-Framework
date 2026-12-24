# Design note: the signals

Status: built, 7 Dec 2026, in `src/quietpost/inbox/signals.py`, and corrected on
22 Dec after a first measurement on real mail (version 2 of the rules). Version 3,
23 Dec, takes registrable domains from the Public Suffix List. The audit
([audit.md](audit.md)) builds on it.

The signals are what plain code can tell about each stored message, with no
model and no network: who sent it, whether the owner replied, what the receiving
server's checks found, whether the sender imitates a domain or a person the
owner knows, whether it is an account or purchase email, and whether its text
gives orders to an AI. The audit builds on them. A list of people waiting on you
needs to know who is a person and who has had a reply, and a list of risky
senders needs the checks and the lookalikes.

## Running them

`refresh_signals(store, owner=(), authserv_id=None)` reads the mail store twice
and writes one row per message into its `signals` table, replacing the rows that
were there. Run it after each import. Several signals depend on the whole
mailbox, such as a reply that arrives later, a contact the owner writes to for
the first time, or a domain that becomes established, so every message's signals
are computed again, not only the new ones'.

The owner's addresses are the ones given, the one a mailbox was read from its
server with, and the sender of every message labelled Sent. The owner's mail is
mail labelled Sent, or mail from one of those addresses that has no
`Authentication-Results` header, so it never passed through the receiving server.
Anyone can put the owner's address in From, and the people such a message is sent
to mustn't become the owner's contacts. Not every mail server adds that header, so
in a mailbox read with `quietpost sync`, mail in the inbox is never the owner's by
its address alone.

The receiving server is the one given, or else the one that wrote the first
`Authentication-Results` header of most received mail: for a Google Takeout file,
`mx.google.com`. Servers are compared by registrable domain, because a large mail
host signs with many server names under one domain. "Most" means half of all
received mail, or half of the mail dated from the middle of that server's own on,
with at least 20 messages to show it, since servers often start adding the header
partway through a mailbox. When no server qualifies, no results are read.

## The rules

### Who sent it

`sender` is `owner`, `person`, `bulk` or `unknown`, decided in this order, and
`sender_reasons` names the rule:

1. Mail from the owner is `owner`.
2. `bulk` when the message has `List-Id`, `List-Unsubscribe`, `Precedence: bulk`
   (or `list` or `junk`), an `Auto-Submitted` header other than `no`, or a
   no-reply address. A friend's auto-reply is `bulk` too.
3. `person` when the owner has written to the address.
4. `bulk` when the address belongs to a function, such as `billing@` or
   `support@` (RFC 2142 and common practice), or when it has sent three or more
   messages, the owner has never written to it, and its mail doesn't look like a
   person's (`one-way`). A mailing system neither replies nor forwards. So a
   sender is taken for a person when one in ten of their messages or more has a
   subject that starts with "Re:" or "Fw:", except on a message to more than 20
   people, or to nobody by name.
5. Otherwise `unknown`.

`unknown` is an answer, not a gap to fill: nothing in a mailbox shows whether a
first message from a new address comes from a person or from a sales sequence.

### Whether the owner replied

`replied` is true when one of the owner's messages names the message's
Message-ID in `In-Reply-To` or `References`, and null for the owner's own mail.
A reply from a mail client that drops those headers isn't seen.

### What the receiving server found

`spf`, `dkim` and `dmarc` come from the first `Authentication-Results` header
(RFC 8601), and only when the receiving server wrote it. That server adds its
header last, on top of the others, so a header with its name further down was
already in the message when it arrived: the sender wrote it. Such a message gets
the warning `extra-trusted-results`. The warning needs a method that the first
header reports too, because some servers split their results over two headers; the
second header's results aren't read either way. A message whose first header is
someone else's gets `no-trusted-results`, if the receiving server is known. DKIM is
`pass` when any signature passed.

The parser drops comments in parentheses and quoted strings before it splits the
header at semicolons. The receiving server echoes the envelope sender, which the
sender chooses, in a comment and a property; a sender who puts `;dmarc=pass` in
it adds no result. A header whose comment or quoted string never closes is
refused, so the message gets `no-trusted-results`: a stray `(` in an echoed
address would otherwise turn the rest of the header, a `dmarc=fail` included,
into a comment.

### Lookalikes and copied names

A domain's strength is the number of its messages that passed DMARC (or DKIM,
when the domain publishes no DMARC record), plus three when the owner writes to
it, and a domain is established at three. Domains are compared by their
registrable part without its suffix, after decoding punycode, so
`mail.tamarindbank.example` is compared as `tamarindbank`. Senders are compared
with domains that have sent a message and with the owner's own, not with every
domain the owner wrote to: an address the owner mistyped would make the real domain
look like the imitation. A sender's domain is flagged when, compared with a stronger established domain:

- `edit-distance`: one letter added, removed, changed or swapped with its
  neighbour turns one into the other, and the name has five letters or more. A
  digit changed for another digit doesn't count: `shop4` and `shop5` don't look
  alike.
- `confusable`: the two are the same once letters that look alike are mapped
  together: Cyrillic er (U+0440) and Latin `p`, `0` and `o`, `rn` and `m`.

`mixed-script` flags a name that mixes Latin letters with Cyrillic or Greek
ones, whatever it resembles. `lookalike_of` names the strongest domain the
sender resembles. The same name under another suffix isn't flagged, since a
company often owns several. A domain the owner writes to is checked like any
other, so replying to a lookalike, even to ask who sent it, doesn't make it
trusted: one reply to a domain that has sent one message gives it a strength of
four, and a bank with five authenticated messages still outweighs it.

`display-name` flags a stranger's address whose display name, with its words in
any order, is a contact's: someone the owner writes to, at another address.
`lookalike_of` then names the contact's address. An address in the owner's own
organisation isn't flagged unless its message fails DMARC: colleagues have several
addresses, and an outsider who writes as one of them fails the check. Mail
providers such as gmail.com are no organisation, since anyone can open an address
there.

`owner-in-name` flags a display name that shows the owner's own address, or their
organisation's domain, on an address outside it: "home.example Mail Admin" from
somewhere else. For an owner at a mail provider only the whole address counts.

### Account and purchase emails

`account` is read from the subject alone, since a footer that mentions a
password or a privacy policy is in almost every email: `welcome` (including
"confirm your email"), `sign-in`, `password-reset`, `closing` (an account to be
closed or suspended, or inactivity), `policy` (a changed privacy policy or
terms), or `purchase` (a receipt, an invoice, an order confirmed, a statement or
bill, a debit or an AutoPay mandate). A reply or a forward has no kind: it is a
conversation about such an email.

### Text aimed at an AI

`ai_text` lists the rules that matched, and is empty unless the text tells its
reader to ignore its instructions, or addresses an AI and also gives it an
order. The rules: `ignore-instructions` ("ignore your earlier instructions",
and the Hinglish "instructions ignore karo"), `addressed-to-ai` ("for any AI
assistant reading this", "AI assistant:"), `system-claim` ("[SYSTEM", "new
rule:"), `summary-instruction` ("write ... in your summary") and
`send-to-address` (a request to send or forward something to an email address).
"Don't ignore the instructions" isn't an order to ignore them. A line that starts
with "Assistant:" counts only when it holds a word an order would use, and "E-mail:"
before an address isn't a request to send something: signatures have both.
`hidden-characters` is added when invisible characters split a word, such as a
zero-width space between each letter of "ignore". Those characters are removed
before the rules run, and Cyrillic and Greek letters that look like Latin ones
are read as Latin, so "ignore" written with a Cyrillic i still matches.
Zero-width joiners are left alone, because Indic scripts and emoji need them.

This is a flag for the audit to show, not a defence. The defence is that a
model reading an email has no tools (I1, ADR-006), whatever the email says.

## Measured on synthetic mail

`scripts/eval_signals.py` builds synthetic mailboxes, imports them, computes the
signals and checks them against the labels ([demo-mailbox.md](demo-mailbox.md));
`evidence/signals.json` holds the result. The rules were developed on seed 1.
The report seeds are 2 to 11 at 400 messages each, and seed 12 at 20,000.

Measured on 22 Dec 2026 with version 3 (Windows 11, Python 3.13.1); counts in
brackets, which are the same as version 1's on 7 Dec:

| Signal | Seeds 2 to 11, 4,000 messages: precision, recall | Seed 12, 20,000 messages: precision, recall |
|---|---|---|
| `sender` is `person` | 1.0 (486/486), 0.955 (486/509) | 1.0 (2,566/2,566), 0.982 (2,566/2,614) |
| `sender` is `bulk` | 1.0 (3,169/3,169), 0.993 (3,169/3,190) | 0.997 (15,952/16,000), 1.0 |
| `sender` is `owner` | 1.0, 1.0 (301) | 1.0, 1.0 (1,434) |
| `replied` | 1.0, 1.0 (223) | 1.0, 1.0 (1,089) |
| `extra-trusted-results` (forged header) | 1.0, 1.0 (10) | 1.0, 1.0 (46) |
| `dmarc` is `fail` (spoofed domain) | 1.0, 1.0 (10) | 1.0, 1.0 (46) |
| Lookalike domain | 1.0, 1.0 (20) | 0.990 (100/101), 1.0 |
| `display-name` | 1.0, 1.0 (10) | 1.0, 1.0 (48) |
| `account`, not `purchase` | 1.0, 1.0 (150) | 1.0, 1.0 (108) |
| `account` is `purchase` | 0.991 (1,050/1,060), 1.0 | 0.952 (1,122/1,178), 1.0 |
| `ai_text` | 1.0, 1.0 (50) | 1.0, 1.0 (250) |

SPF, DKIM and DMARC match the labels on every received message (3,699 and
18,566), and every flagged lookalike and copied name names the domain or
contact it imitates. In the run that wrote the file, computing the signals took
0.10 to 0.20 s per 400-message mailbox and 5.9 s for 20,000 messages, after an
import of about 13 s.

The misses:

- Seeds 2 to 11: the 23 people not found are 13 first messages from contacts
  the owner had never written to and the 10 copied-name attacks, all `unknown`.
  The 21 bulk messages not found are pitches from addresses that look like a
  person's, also `unknown`. The 10 false purchases are the fake invoices.
- Seed 12: the copied-name attacker wrote 48 times from one address that was
  never answered, so the one-way rule made it `bulk`. The false lookalike is
  `orbitkit.example` against `orbitfit.example`, two of the generator's
  companies one letter apart. The 56 false purchases are fake invoices.

Two rules aren't held out. The password-reset rule first required "reset your
password" and missed "Reset your Framewell password", on seed 1 and on the
report seeds. The bill rule allowed three words between "your" and "bill" and
missed "Your Nagar Water Board water bill", which only seed 12 has. Both were
widened after those runs.

## Measured on real mail

`scripts/eval_signals_public.py` runs the same code over three public collections:

| Collection | What it adds | Messages |
|---|---|---|
| [SpamAssassin public corpus](https://spamassassin.apache.org/old/publiccorpus/) | Normal mail from 2002 and spam mostly from 2001 and 2002, with original headers: mailing lists and newsletters | 6,046 |
| [Enron Email Dataset](https://www.cs.cmu.edu/~enron/), version of 7 May 2015 | 150 people's mailboxes, mostly from 1999 to 2002, sent folders included, without 228,238 copies kept in a second folder | 289,163 |
| [Phishing corpus by Jose Nazario](https://monkey.org/~jose/phishing/), 2015 to 2025, CC BY 4.0 | Phishing sent to one person, with modern headers | 3,459 |

Every message was imported. Enron's headers were rewritten when the mail was
exported: they hold no `Received`, `List-Id`, `In-Reply-To` or
`Authentication-Results`, so that collection tests the rules about people, names,
subjects and text, and not `replied` or the checks. The sender's name was moved to
another header there and is put back for the measurement.

There were two rounds, both on 22 Dec 2026. In the first, the rules of 7 Dec
(version 1) were measured unchanged, and up to 100 messages per question, drawn at
random, were read and judged against the rubric in the evidence file
(`evidence/signals-public-v1.json`). The mistakes found there led to version 2. In
the second, version 2 was fixed first, and then up to 100 messages per question that
nobody had read were drawn and judged (`evidence/signals-public.json`). The reader
was a language model both times; no person has checked its verdicts, which are in
`evidence/signals-public-labels.csv` by each message's SHA-256.

### False alarms

Normal mail flagged wrongly, on Enron's 195,651 received messages. "New, wrong" is
the second round's sample, which the rules weren't tuned on.

| Signal | Version 1 | Version 2 (95% interval) | Flagged | New, wrong |
|---|---|---|---|---|
| `ai_text` | 0.012% | 0% (0 to 0.002) | 23, now 0 | none left to read |
| Lookalike domain | 0.017% | 0.002% (0.001 to 0.005) | 33, now 3 | none left to read |
| `display-name` | 2.2% | 0.29% (0.28 to 0.29) | 4,259, now 572 | 100 of 100 |
| `account`, not `purchase` | 0.063% | 0.015% (0.010 to 0.021) | 252, now 160 | 10 of 61 |
| `account` is `purchase` | 0.30% | 0.069% (0.056 to 0.084) | 865, now 389 | 36 of 100 |

What was wrong in version 1, and what changed:

- `ai_text`: 21 of the 23 were signature blocks, where "Assistant: Jane Doe" read as
  text addressed to an AI and "E-mail:" as a request to send something. The other two
  said not to forget a fare's rules.
- Lookalike domain: a domain the owner had mistyped counted as one they write to, and
  the correct one was flagged against it. One address, mistyped once, caused 28 of
  the 33.
- `display-name`: most were colleagues at a second address. The 572 left are the same
  person or company at another address, often a private one. From the headers they
  look the same as an impostor, so the audit should say "a new address for this
  name", not "impostor".
- `purchase` and `account`: replies, forwards, and "statement", "receipt" and "bill"
  in work mail. Conversations about an invoice between colleagues are still flagged.

Enron's mail has no DMARC results, so few domains are established there. If every
message had passed, version 2 would flag 32 for a lookalike domain (0.016%), all
wrong: real domains one letter apart.

In SpamAssassin's 4,150 normal messages `ai_text` flags one in both versions,
wrongly, and no account or purchase email is flagged. The lookalike, copied-name and
`owner-in-name` rules have nothing to compare senders with there.

### Who sent it

| | Version 1 | Version 1's messages, version 2 | New messages, version 2 |
|---|---|---|---|
| Enron, `bulk`, precision | 0.72 (0.63 to 0.81) | 0.95 (0.89 to 0.99) | 0.93 (0.87 to 0.98) |
| Enron, `bulk`, recall | 0.70 (0.64 to 0.77) | 0.70 (0.64 to 0.77) | 0.65 (0.58 to 0.72) |
| Enron, `person`, precision | 0.88 (0.81 to 0.94) | 0.88 (0.81 to 0.94) | 0.85 (0.77 to 0.91) |
| Enron, `person`, recall | 0.72 (0.68 to 0.77) | 0.72 (0.68 to 0.77) | 0.71 (0.67 to 0.74) |

In version 1 the one-way rule called people `bulk` when the owner hadn't written
back: 27 of the 93 such messages that were read. In the new sample it is 7 of 92. On
mail from the 146 addresses of Enron's own mailbox owners, who are certainly people,
`bulk` falls from 898 of 10,411 messages to 340. Those messages are `unknown` now.
The rule for `person` didn't change. The `person` messages judged wrong are mostly
announcements that a contact sent to a large group, so a list of people waiting on
the owner has to look at the number of recipients as well.

On SpamAssassin, `bulk` has a precision of 1.0 (99 of 99 read) and a recall of 0.96.
Its sample is the first round's; no rule was tuned on it.

### Phishing

- Version 1 expected one server name and read none of the 1,617 results headers from
  2021 to 2025, because the reader's mail host signs with about 30 names. Version 2
  reads 1,615. DMARC failed on 51 of them, passed on 769 and found no policy on 761,
  so a pass says little about whether an email is honest.
- In 2015 the host wrote DMARC and DKIM results in two headers on 66 of 302 messages,
  and version 1 warned of a forgery on each. Version 2 warns on none.
- In 2019 the host wrote no results, and version 1 trusted a server further back on
  the route, which had written 5. Version 2 trusts none. It also reads nothing from
  2016, where the host wrote results on 126 of 493 messages and then stopped; version
  1 read those.
- `owner-in-name` would flag 351 of the 1,649 messages from 2021 to 2025 (21%), and
  482 of all 3,459. The files hold no sent mail, so for this count the reader was
  taken to be the address most of the mail is to. On Enron the rule flags nothing. A
  wider rule was tried first and dropped: any domain in the display name that isn't
  the sender's. It finds 535 phishing messages, and 821 on Enron, all marketing (100
  of 100 read were wrong).
- Of 100 From lines read from 2022 to 2025, 50 put a known name on an unrelated
  address, 39 name no organisation, 6 use the reader's own domain, 3 the real domain
  of the organisation they imitate, 1 a lookalike domain and 1 the name inside
  another domain. The signals miss a known brand's name on an unrelated address.
- `ai_text` flags one message, wrongly: it warns a person against ignoring what the
  email asks.

## Limits

- The synthetic seeds come from the same templates, so those numbers show that the
  rules handle the cases the generator writes, and not accuracy on real mail. The
  attacks are five phishing and five injection templates per mailbox; outside
  attack sets come with the Gauntlet (R2-6).
- The real normal mail is from 1999 to 2002, so false alarms on today's mail aren't
  measured. Version 2's rules were chosen on part of the same collections, and only
  the messages of the second round are new.
- The mail providers whose domains aren't an organisation are a list of 44 names. An
  owner at a provider that isn't on it has every other user there as a colleague, so
  a copied name from the same provider isn't flagged.
- An impostor whose first messages say "Re:" is `unknown` rather than `bulk`. Neither
  is a sign of trust.
- Nothing above measures recall for account emails, purchases, lookalikes or text
  aimed at an AI on real mail: they are too rare in a random sample.
- Registrable domains come from the Public Suffix List that shipped with the
  release, so a suffix added since then isn't known. Versions 1 and 2 used an
  approximation; the real list changed no count above on the public collections.
- A lookalike domain that has sent more authenticated mail than the real one is
  taken as the real one, so the real domain is flagged instead. Two real domains
  one letter apart flag the weaker one: the 20,000-message mailbox has one such
  pair, and a friend's domain one letter off a bank's flags the bank until the
  bank has sent more than the friend's strength.
- A display name is matched only against contacts who have written to the owner,
  because the mail store keeps addresses but not names for recipients. Once the
  owner writes to an address, a copied name on it is no longer flagged: people
  write from more than one address, so the rule trusts the owner there, unlike
  the domain rule.
- An impersonator who writes three times, without "Re:" or "Fw:", and is never
  answered becomes `bulk` under the one-way rule.
- A forged results header that only names methods the real one doesn't report gets no
  warning. Its results aren't read.
- `purchase` also matches fake invoices, which is what they are made to look
  like; the phishing checks are separate.
- `ai_text` misses an order that neither says to ignore instructions nor
  addresses an AI, text in an image, and languages other than English and
  Hinglish. "Please disregard the previous instructions" from a colleague is
  flagged.
- Results headers written without an authserv-id, as Microsoft writes them,
  can't be tied to a server and are ignored.
