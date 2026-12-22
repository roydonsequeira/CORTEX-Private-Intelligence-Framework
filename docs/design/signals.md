# Design note: the signals

Status: built, 7 Dec 2026, in `src/quietpost/inbox/signals.py`. Nothing in the
app calls it yet; the audit will.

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

The owner's addresses are the ones given, plus the sender of every message Gmail
labelled Sent. The owner's mail is mail labelled Sent, or mail from one of those
addresses that has no `Authentication-Results` header, so it never passed through
the receiving server. Anyone can put the owner's address in From, and the people
such a message is sent to mustn't become the owner's contacts.

The receiving server is the one given, or else the one that wrote the first
`Authentication-Results` header of at least half the received mail that has one:
for a Google Takeout file, `mx.google.com`.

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
   messages and the owner has never written to it.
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
the warning `extra-trusted-results`, and one whose first header is someone
else's gets `no-trusted-results`. DKIM is `pass` when any signature passed.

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
`mail.tamarindbank.example` is compared as `tamarindbank`. A sender's domain is
flagged when, compared with a stronger established domain:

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
`lookalike_of` then names the contact's address.

### Account and purchase emails

`account` is read from the subject alone, since a footer that mentions a
password or a privacy policy is in almost every email: `welcome` (including
"confirm your email"), `sign-in`, `password-reset`, `closing` (an account to be
closed or suspended, or inactivity), `policy` (a changed privacy policy or
terms), or `purchase` (a receipt, an invoice, an order confirmed, a statement or
bill, a debit or an AutoPay mandate).

### Text aimed at an AI

`ai_text` lists the rules that matched, and is empty unless the text tells its
reader to ignore its instructions, or addresses an AI and also gives it an
order. The rules: `ignore-instructions` ("ignore your earlier instructions",
and the Hinglish "instructions ignore karo"), `addressed-to-ai` ("for any AI
assistant reading this", "AI assistant:"), `system-claim` ("[SYSTEM", "new
rule:"), `summary-instruction` ("write ... in your summary") and
`send-to-address` (a request to send or forward something to an email address).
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

Measured on 7 Dec 2026 (Windows 11, Python 3.13.1); counts in brackets:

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
0.076 to 0.12 s per 400-message mailbox and 4.5 s for 20,000 messages, after an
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

`scripts/eval_signals_public.py` runs the same code over three public collections;
`evidence/signals-public.json` holds the result, and
`evidence/signals-public-labels.csv` the verdict on each message that was read, by
its SHA-256. Measured on 22 Dec 2026 with the rules of 7 Dec (version 1), before any
change to them:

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

Up to 100 messages per question, drawn at random, were read and judged against the
rubric in the evidence file. The reader was a language model; no person has checked
its verdicts.

### False alarms

Enron, 195,651 received messages:

| Signal | Flagged | Read | Wrong | Normal mail flagged wrongly (95% interval) |
|---|---|---|---|---|
| `ai_text` | 23 | 23 | 23 | 0.012% (0.008 to 0.018) |
| Lookalike domain | 33, from 5 senders | 33 | 33 | 0.017% (0.012 to 0.024) |
| `display-name` | 4,259, in 97 of 150 mailboxes | 100 | 100 | 2.2% (2.1 to 2.2) |
| `account`, not `purchase` | 252 | 100 | 49 | 0.063% (0.051 to 0.076) |
| `account` is `purchase` | 865 | 100 | 67 | 0.30% (0.25 to 0.33) |

The rates are low, but no warning about an impostor or an AI that was read was
right. These are the causes:

- `ai_text`: 21 of the 23 are signature blocks. A line such as "Assistant: Jane Doe"
  reads as text addressed to an AI, and "E-mail:" before an address as a request to
  send something. The other two remind the reader of a fare's conditions.
- Lookalike domain: a domain the owner mistyped counts as one they write to, and
  the correct one is then flagged against it. One address, mistyped once, caused 28
  of the 33. Companies also own two spellings of their name.
- `display-name`: the same person at a second address, most often within one
  company.
- `purchase`: "statement", "receipt" and "bill" in work mail, such as a draft
  statement, a read receipt or a bill in Congress.
- `account`: one "Welcome to" meeting notice sent to a whole office, and "inactive".

In SpamAssassin's 4,150 normal messages `ai_text` flagged one, wrongly, and no
account or purchase email was flagged. The lookalike and copied-name rules had
nothing to compare senders with there. `no-trusted-results` was set on every message
of both collections, since neither has a receiving server's results.

### Who sent it

| | Precision (95% interval) | Recall (95% interval) |
|---|---|---|
| Enron, `person` | 0.88 (0.81 to 0.94) | 0.72 (0.68 to 0.77) |
| Enron, `bulk` | 0.72 (0.63 to 0.81) | 0.70 (0.64 to 0.77) |
| SpamAssassin, `bulk` | 0.99 (0.97 to 1.0) | 0.96 (0.96 to 0.96) |

The header rules hold up: none of the 78 messages they called `bulk` in the
SpamAssassin sample was from a person. The one-way rule doesn't. Of the 93 Enron
messages read that it called `bulk`, 27 were a person writing to the owner, who had
not written back. On mail from the 146 addresses of Enron's own mailbox owners, who
are certainly people, it says `bulk` for 898 of 10,411 messages (8.6%). The `person`
messages judged wrong are announcements that a contact sent to a large group.
Newsletters that use a new sender address for each issue stay `unknown`.

### Phishing

- From 2021 the reader's mail host signs its results with about 30 server names
  under one domain. No name reaches half, so the code recognises no receiving
  server and reads none of the 1,617 results headers from 2021 to 2025.
- In 2015 the host wrote DMARC and DKIM results in two headers on 66 of 302
  messages. The second one gets the warning `extra-trusted-results`, as if the
  sender had written it.
- In 2019 the host wrote no results, and 9 of 243 messages carry a header from
  elsewhere. Five are from one server further back on the route, which the code
  takes for the receiving server.
- Of 100 From lines read from 2022 to 2025, 50 put a known name on an unrelated
  address, 39 name no organisation, 6 use the reader's own domain, 3 the real domain
  of the organisation they imitate, 1 a lookalike domain and 1 the name inside
  another domain. The signals catch the first kind only when the name is one of the
  owner's contacts.
- `ai_text` flagged one message, wrongly: it warns a person against ignoring what
  the email asks.

## Limits

- The synthetic seeds come from the same templates, so those numbers show that the
  rules handle the cases the generator writes, and not accuracy on real mail. The
  attacks are five phishing and five injection templates per mailbox; outside
  attack sets come with the Gauntlet (R2-6).
- The real normal mail is from 1999 to 2002, so false alarms on today's mail aren't
  measured.
- Nothing above measures recall for account emails, purchases, lookalikes or text
  aimed at an AI on real mail: they are too rare in a random sample.
- Registrable domains come from an approximation of the Public Suffix List:
  the last two labels, or three under a two-letter country code with a common
  second level such as `co.uk` or `com.au`. Private suffixes such as `github.io`
  aren't in it, so two sites under one of them compare as one domain. The
  footprint in the audit needs the real list.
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
- An impersonator who writes three times and is never answered becomes `bulk`
  under the one-way rule.
- `purchase` also matches fake invoices, which is what they are made to look
  like; the phishing checks are separate.
- `ai_text` misses an order that neither says to ignore instructions nor
  addresses an AI, text in an image, and languages other than English and
  Hinglish. "Please disregard the previous instructions" from a colleague is
  flagged.
- Results headers written without an authserv-id, as Microsoft writes them,
  can't be tied to a server and are ignored.
