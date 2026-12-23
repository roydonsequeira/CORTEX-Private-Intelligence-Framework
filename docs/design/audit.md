# Design note: the audit without a model

Status: built, 23 Dec 2026, in `src/quietpost/audit/`. `quietpost import` and
`quietpost demo` print its counts, the API serves its results, and the
[Audit page](pages/audit.md) shows them.

The audit answers five questions about a mailbox with plain code: who is waiting on
you, which newsletters you never open, who has your data, which of those
organisations had a known breach, and which senders look risky. It reads the mail store
and the signals
([signals.md](signals.md)), needs no model, and names the message behind every
finding. The parts that need a model (subscriptions, bills) come later.

| Question | Function | Module |
|---|---|---|
| Who is waiting on you | `people_waiting(store)` | `waiting.py`, `threads.py` |
| Which newsletters you never open | `never_opened(mailing_lists(store))` | `mailings.py` |
| Who has your data | `organisations(store)` | `footprint.py` |
| Which of them were breached | `find_breaches(store, organisations)` | `breaches.py` |
| Which senders look risky | `risky_senders(store)` | `risky.py` |

Run `refresh_signals` after an import and before any of them.
[How long it takes](#how-long-it-takes) has the times.

Names, subjects and the sentence that asks are the sender's own text. The page shows
them as quoted content (I6).

## People waiting on you

A conversation is on the list when the last thing its other side wrote asks you for
something and you have written nothing in it since.

Conversations come from Gmail's thread number, which a Takeout file has. Other mail is
joined by Message-ID, In-Reply-To and References, and a reply that has none of those by
its subject and the person it is with, when no more than 30 days lie between them.

Only the sender's own words are read. Quoted lines, the messages quoted or forwarded
below, and a signature after `-- ` are cut first. A sentence then counts as an ask when it
is a question, or a request such as "please send", "could you" or "let me know". These
don't count: greetings ("how are you?"), offers ("let me know if you have questions"),
conditions that need no answer when they don't apply ("let me know if the time doesn't
work"), remarks in brackets, and a question inside a text of more than 1,200 characters.

The message has to be to you by name, with at most 10 recipients (4 for a request that
isn't a question). When it opens with someone else's name ("Rohan, can you…"), it isn't
yours. Your own addresses are the ones you sent from, the ones that go by your display
name, and any address that gets a fifth or more of the mail people send to one address.

Mail from machines, spam, messages that fail DMARC and copied names are passed over. They
neither ask nor answer: a message like that landing last in a thread would otherwise hide
the real question above it, and anyone can send one.

An answer sent as a new email counts when it goes to the same person within 30 days and
its subject shares a word that few subjects in the mailbox have, such as a company's
name. In every other case `wrote_since` says when you next wrote to that person, and the
page says so.

`known` is false for a sender you never wrote to. The page shows those apart.

You can dismiss an entry. The mail store keeps a hash of the message's Message-ID, sender,
date and subject, so the entry stays dismissed when a newer export of the mailbox is read.
A new question from the same person is a new message, and is listed.

## Newsletters you never open

A newsletter is one sender address whose mail has `List-Id`, `List-Unsubscribe` or a bulk
`Precedence`. Grouping by `List-Id` alone would split a newsletter whose mailing service
writes a new one for each issue. A list that three or more people write to is a
discussion, and is kept as one list whoever wrote.

Gmail's export labels each message `Opened` or `Unread`. A newsletter is never opened when
at least 3 of its messages say `Unread` and none says `Opened`. A message with neither
label is unknown, and never counts as unopened: an export from an account set to another
language may name the labels in it.

`unsubscribe` is `one-click` (RFC 8058), `link`, `email` or `none`.

## Who has your data

Organisations are counted by registrable domain, from the
[Public Suffix List](https://publicsuffix.org): `mail.example.co.uk` and `example.co.uk` are
one, and two names right under `co.uk` are two. The list ships with Quietpost, unchanged, under the
Mozilla Public License 2.0.

`evidence` says what shows it, the strongest first: `account` (a welcome, a sign-in alert,
a password reset), `purchase` (a receipt, a bill), `mailing` (a list you are on) or
`notice` (other automatic mail). The first two mean an account; the others mean that the
organisation has your address.

People don't count, and neither do delivery reports, your own employer, or users of a mail
provider. On a discussion list the host counts, and those who write on it don't. A single
message from an address such as `billing@` doesn't count unless a mailing system plainly
sent it, because that is how a fake invoice looks.

## Known breaches

`refresh_catalogue(store)` downloads the public catalogue of
[Have I Been Pwned](https://haveibeenpwned.com/) (CC BY 4.0) and keeps it in the mail store.
It is the only function in the audit that connects to anything. It sends one request, with
nothing from the mailbox in it, and only when it is called. Everything after that works
from the stored copy, with no network. A redirect, an answer that isn't the catalogue, or
one with fewer than half the entries of the stored copy is refused, and the stored copy
stays.

On 22 Dec 2026 the catalogue had 1,063 entries, 1.1 MB. 996 can be matched. The rest name no
site, or are flagged as fabricated, spam lists, malware or stealer logs, which aren't
breaches of the site they name.

A match says that the organisation was breached. It doesn't say that you were in it:
checking an address would mean sending it. `known_before` says whether you already had mail
from the organisation on the date of the breach. Wherever a breach is shown, the page
names Have I Been Pwned and links to it; the licence asks for that.

## Senders that look risky

`risky_senders` groups what the [signals](signals.md) flagged by sender address, and gives
the reasons in this order:

| Reason | What it means |
|---|---|
| `lookalike-domain` | The domain imitates one you get mail from |
| `failed-sender-check` | DMARC failed: the domain in From says it didn't send this |
| `forged-results` | The message arrived with a results header under your own server's name |
| `owner-in-name` | The display name shows your own address or domain |
| `ai-text` | The text gives orders to an AI |
| `copied-name` | The display name is a contact's, and the address isn't theirs |

A sender whose only reason is `copied-name` goes on a list of its own, "a new address for
a name you know". On the Enron mail, everyone flagged for it was the same person or company
at another address ([signals.md](signals.md#measured-on-real-mail)). Mail in Spam and Trash
is left out, because your mail provider has already judged it.

A sender that isn't on the list isn't safe. A fake invoice from a domain that passes its
checks, for example, breaks no rule here.

## Over the API

| Route | What it returns |
|---|---|
| `GET /inbox` | What has been read, and how far an import has got |
| `GET /inbox/waiting`, `/newsletters`, `/organisations`, `/risky` | One section each, so that a page can fill in as they finish |
| `PUT` and `DELETE /inbox/waiting/{id}/dismissed` | Dismiss an entry, or put it back |
| `GET /inbox/messages/{id}` | One email as paragraphs of text, with where its links go, what it hid, the images that weren't loaded, and what it fails |
| `POST /inbox/breach-list` | Downloads the breach catalogue. The only route that connects to anything |

A section is kept in memory until the mailbox, the breach catalogue or the day changes.
While an import runs, or after one that stopped half-way, the sections answer 409 and say
what to do. Signals that are missing, or that an older version's rules made, are computed
first.

Only Quietpost's own pages may use these routes. CORS would let a page on any local port
read them, and it doesn't stop another site from sending a POST with no body, so each
request's `Origin` and `Sec-Fetch-Site` are checked too. The agent can't reach them:
`web_fetch` refuses addresses on your computer, and code in the sandbox has no network.

## Measured on synthetic mail

`scripts/eval_audit.py` checks the audit against the synthetic mailbox's labels
([demo-mailbox.md](demo-mailbox.md)). The rules were developed on seed 1.
`evidence/audit.json`, 23 Dec 2026:

| | Seeds 2 to 11, 4,000 messages: precision, recall | Seed 12, 20,000 messages: precision, recall |
|---|---|---|
| People waiting, known senders | 1.0 (86/86), 0.935 (86/92) | 1.0 (471/471), 1.0 |
| Newsletters never opened | 1.0, 1.0 (89) | 1.0, 1.0 (15) |
| Organisations | 1.0, 1.0 (395) | 0.985 (191/194), 0.995 (191/192) |
| Organisations with an account | 1.0, 1.0 (258) | 0.992 (129/130), 0.992 |
| Breaches, against a made-up catalogue | 1.0, 1.0 (95) | 0.980 (48/49), 1.0 |
| Risky senders | 1.0 (55/55), 0.809 (55/68) | 0.969 (31/32), 0.939 (31/33) |

The 6 people missed are first messages from new contacts. All 6 are on the separate list of
new senders, with 2 sales pitches. No phishing or injected message is on either list. The
3 wrong organisations in the large mailbox are two cold senders and a fake invoice's
sender, which wrote about 30 times each. The one missed is one letter off another company.

The risky senders are scored against everyone who sent phishing or text aimed at an AI
outside Spam. The 13 missed are fake invoices, which no signal catches, and copied names,
which go on the other list.

## How long it takes

`scripts/measure_import.py` times the way from a Takeout file to the audit's first result.
Its mailbox is synthetic: 100,002 messages in 8.1 GB, of which 2,500 messages with a large
file make up 6.0 GB, and an average text of 3,912 characters. On a laptop with a Core
i9-12900H, Windows 11 and Python 3.13, on 23 Dec 2026 (`evidence/import-speed.json`):

| Step | Seconds |
|---|---|
| Import, with 4 worker processes | 60 |
| Signals | 23 |
| People waiting, the first result | 5 |
| The other three sections | 6 |

So the first result comes after 88.5 s and the whole audit after 94.5 s. The main process
held at most 400 MB of memory and each worker 134 MB, and the mail store took 742 MB. A
mailbox of 1,000 messages takes about a second. Keeping where every link goes costs 13 of
those seconds and 165 MB: a newsletter in this mailbox has about 116 links.

## Measured on real mail

Synthetic mail asks for things in a few fixed sentences. `scripts/eval_audit_public.py`
measures the list of people waiting on the 150 mailboxes of the Enron collection
([signals.md](signals.md#measured-on-real-mail) says where it comes from). The owners were
split in two by a hash of their name. The rules were written on one half, and finds from
the other half, drawn by hash, were read in three rounds:

| Round | Right, of those read |
|---|---|
| 1, first rules | 79 of 100 |
| 2, after fixes from round 1 | 84 of 100 |
| 3, the rules as they are | 88 of 100 (95% interval 0.80 to 0.93) |

So about one entry in eight is wrong on this mail. Most of the wrong ones in round 3 are
courtesies and conditions ("let me know of any issues"), jokes and rhetorical questions.
Nothing in a message separates these cleanly, so the page shows the sentence that asks
and lets you dismiss it.

The other numbers:

- Of 100 messages the list left out, from people the owner writes to, 4 should have been on
  it. Scaled to all of them, the list holds about 78% of the real asks. The range is wide,
  57% to 91%.
- For senders the owner never wrote to, 37 of 50 were right. Rules changed after that
  reading, so no sample tests them as they are.
- Over all 150 mailboxes, 2 senders look risky and 216 are a known name on a new address,
  up to 28 in one mailbox. Nobody has read these, and this mail has no sender checks.
- Of 100 organisations read, 99 were right. The one wrong is the owner's own employer, in a
  mailbox where the owner's address isn't known.
- All 1,651 phishing emails of 2021 to 2025, treated as ordinary mail: 100 land on the list
  of new senders, and 23 senders are listed as having an account with the owner. A mail
  provider's spam folder would hold many of them, and messages there don't count.

The verdicts were given by a language model that followed the rubric in the script, and no
person has checked them. `evidence/audit-public-labels.csv` holds them by the SHA-256 of
each message, and no text from the collection is kept.

## Limits

- The real mail is office mail from 1999 to 2002, in English. Mail from today, and Hindi or
  Hinglish beyond the few phrases in the synthetic mailbox, isn't measured.
- An answer given by phone, or from another account, still looks like no answer.
- A question in a group thread is taken off the list when anyone writes after it without
  asking something. That loses some real asks.
- Gmail's `Opened` label is taken at its word.
- Brands that send through a mailing service's own domain (`brand.mailer.example`) count as
  the service.
- A breach is matched by registrable domain only. An organisation breached under another of
  its domains isn't found.
