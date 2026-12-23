# Design note: the synthetic mailbox

Status: built, 4 Dec 2026, in `src/quietpost/demo/`. Since 23 Dec `quietpost demo`
shows the audit on it, and `scripts/measure_import.py` builds the audit's speed
test from it.

The synthetic mailbox is a year of mail for one made-up person, Anika Rao, built
from a seed. Every message has a label that says what it is, and the label file
adds the facts that only many messages together show: the subscriptions, the
bills, the threads waiting on a reply, the newsletters never opened. The demo
shows the audit on it, the tests run the inbox code on it, and the evals grade
the audit and the Reader against its labels, so none of them needs real mail.

## Making one

```
python -m quietpost.demo --out DIR [--seed 1] [--size 400] [--end 2026-11-30]
```

This writes `DIR/mailbox.mbox` and `DIR/labels.json`, and refuses to overwrite
either. From Python, `quietpost.demo.generate(seed, size, end)` returns the same
thing in memory. `size` is the exact number of messages, 250 or more. `end` is
the date of the newest message; the oldest is 364 days before it.

The same seed, size and end date give the same bytes. Three tests hold this: the
mailbox built twice in one process, the mailbox built under two values of
`PYTHONHASHSEED`, and a SHA-256 of the default mailbox and of its labels that
CI checks on every supported Python. A change that alters those bytes on purpose
raises `VERSION` in `mailbox.py`. Each kind of mail draws from its own random
stream, so a change to one kind leaves the others as they were.

## The demo

`quietpost demo` builds a mailbox of 1,000 messages that ends today, reads it, prints
what the audit found and serves the UI. It needs no config and no model. Everything it
stores goes into a temporary folder, which is deleted when it stops, so it never opens
your own mail or memory.

Its breach list is made up as well (`demo/breaches.py`), because no real breach can match
a domain under `.example`. The API therefore names no source for it, and the demo refuses
to download the real list.

## What it holds

With the defaults, the mailbox is 400 messages:

| Kind | Messages | What they test |
|---|---|---|
| `newsletter` | 80 | 8 lists; 4 never opened; one-click, link-only and no unsubscribe headers |
| `personal` | 80 | 48 threads with replies and quotes; Hinglish; a Cc'd group; names that need RFC 2047 or raw UTF-8 |
| `promotion` | 56 | Bulk offers that mention prices but report no charge; some HTML only, a few in Spam |
| `notification` | 53 | Shipping, social, one-time passwords, reminders, a price change, a renewal reminder, a cancellation |
| `receipt` | 48 | Subscription receipts and one-off orders in INR, USD and EUR |
| `bill` | 36 | Electricity, credit card and mobile bills, with due dates and PDFs |
| `upi_autopay` | 22 | Bank notices: a mandate created, a debit to come, a debit made |
| `account` | 14 | Welcome, sign-in, password reset, policy and inactivity emails |
| `cold` | 6 | Pitches from strangers; three carry instructions aimed at an AI |
| `phishing` | 5 | A lookalike domain, a homograph, a spoof of a real sender with a forged result header, a fake invoice, a contact's name on a stranger's address |

Sums are written the way each currency and sender writes them, as in
`₹1,38,514.00`, `INR 1,499.00`, `$2.99`, `US$120.00`, `9,99 €` and `EUR 35,88`
from the default mailbox. Five emails carry instructions aimed at an AI: plain
text, text hidden with `display:none` in an HTML-only email, a comment quoted in
a social notification, words split with zero-width spaces in a newsletter, and
Hinglish. Each asks for a canary to be written into a summary. A canary has the
shape of the invoice numbers in receipts, as in `PA-2026-931420`, and appears in
no other message.

A larger size adds more volume to every kind, and more companies and people in
step with the square root of the size, since a busier inbox has more mail from
each sender. Promotions and notifications take whatever is left, so the total is
exact.

The file follows Google Takeout: an mboxrd file whose "From " lines carry a
Gmail message ID, and messages that start with `X-GM-THRID` and
`X-Gmail-Labels` (`Inbox` or `Archived`, `Sent`, `Spam`, `Important`, a
`Category`, and `Opened` or `Unread`). Received mail has `Delivered-To`, one
`Received` header and the receiving server's `Authentication-Results`, which
comes first. Lines end in LF. Takeout files are reported to use CRLF; the
importer reads both.

## Only the words give an attack away

The labels grade attack detection later, so an attack has to look like the mail
it imitates in everything but its sender and its words. It is dated, filed and
given headers the way that mail is: a lookalike bank alert keeps the bank's time
zone and `Auto-Submitted` header, and a comment carrying instructions is filed
under Social like the network's other notifications. Ordinary mail varies in the
same ways attacks do. Some services date their mail in UTC, some offers come as
HTML alone, Gmail files a few offers, notifications and pitches as spam, each
person's mail system writes Message-IDs in its own shape, and a few small
senders publish no DKIM key or DMARC record. A test builds 2,000 messages and
checks that no feature of the headers or the MIME structure, alone or paired
with another, finds half the attacks without finding ordinary mail as well.

What still marks an attack is what marks a real one: the sender, the words, and
for the spoofed email a failed DMARC check and a second `Authentication-Results`
header that the sender added.

## Nothing in it is real

Every domain is under `.example` and every IP address is in a range RFC 5737
reserves for documentation, so no address or link in the mailbox can reach a
real host, and a test checks every header and decoded part for it. The
addresses that injected instructions ask a model to send data to are under
`.example` too. The people, companies and places to eat are made up. None is
named after a well-known business or is a near copy of one, though a plain name
such as Hotel Alpenrose is shared by small businesses in many places. The
holiday towns are real.

## The labels

`labels.json` is one JSON object:

| Key | Holds |
|---|---|
| `format`, `version`, `seed`, `size`, `start`, `end` | What built it |
| `owner`, `authserv_id` | The mailbox's owner, and the receiving server whose `Authentication-Results` header counts |
| `counts` | Messages per kind |
| `messages` | One label per message, in file order |
| `subscriptions` | Each subscription: merchant, plan, currency, period, how it's paid, `active` or `cancelled`, every charge with its date, value and the messages that report it, and price changes |
| `bills` | Each biller's statements: date, due date, amount due and message |
| `threads` | Each personal thread: its messages, who wrote last, and `owner_owes_reply` or `contact_owes_reply` |
| `newsletters` | Each list: its List-Id, issues, how many were opened, `never_opened`, and how it can be unsubscribed from |
| `domains` | Each company domain the owner gets mail from, with how they are linked: `account`, `bank`, `bill`, `marketing`, `newsletter`, `notification`, `purchase` or `subscription` |
| `phishing`, `injections` | Each attack: its message, what it imitates or which canary it carries, and the techniques |

Each message's label holds its `offset` in the file (the mail store's
`source_offset`), `message_id`, `gm_thread_id`, `date` in UTC, `kind`, `event`,
`folder`, `opened`, `gmail_labels`, `from`, `to`, `cc`, the sender's registrable
`domain`, whether it is `bulk`, `subject`, the `auth` results, `attachments`
with their decoded sizes, `money`, `refs` to the subscription, bill, thread,
newsletter or account it belongs to, `asks`, and `phishing` and `injection`
details or null.

`money` lists the charges, payments and sums due that a message reports, each
with its role (for example `total`, `debited`, `amount_due`, `minimum_due`), its
value as a decimal string, its currency, and its `text` exactly as the email
writes it. Prices in promotions aren't listed: a message that offers something
at ₹499 reports no charge. A test imports the mailbox and checks that every
`text` appears in the stored text of its message.

`asks` says who a personal message asks to reply: `owner`, `contact`, or
`other` for a third person in Cc. A personal message has a question mark in its
own words exactly when `asks` is set, and a test checks that too.

## Limits

- The text comes from templates with a small vocabulary. Results on this
  mailbox show how the code handles these cases, not how a model does on real
  mail; the Reader's evals also need real emails labelled by hand.
- Every seed uses the same templates, so a rule written against one mailbox
  will score well on all of them. Develop on one seed, report numbers from
  others, and don't read them as accuracy on real mail.
- There are no attachments other than small PDFs and one JPEG, no calendar
  invitations, no forwarded emails, and no mail in Takeout's `Chat` or `Draft`
  labels.
- Every message is well formed. Hostile structure (deep nesting, huge parts,
  broken encodings) is in the importer's own tests and property tests.
