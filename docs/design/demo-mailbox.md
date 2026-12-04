# Design note: the synthetic mailbox

Status: built, 4 Dec 2026, in `src/quietpost/demo/`. Nothing in the app uses it
yet: `quietpost demo` and the audit's speed test come with the Audit page.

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

## What it holds

With the defaults, the mailbox is 400 messages:

| Kind | Messages | What they test |
|---|---|---|
| `newsletter` | 80 | 8 lists; 4 never opened; one-click, link-only and no unsubscribe headers |
| `personal` | 80 | 43 threads with replies and quotes; Hinglish; a Cc'd group; names that need RFC 2047 or raw UTF-8 |
| `promotion` | 57 | Bulk offers that mention prices but report no charge |
| `notification` | 54 | Shipping, social, one-time passwords, reminders, a price change, a renewal reminder, a cancellation |
| `receipt` | 48 | Subscription receipts and one-off orders in INR, USD and EUR |
| `bill` | 36 | Electricity, credit card and mobile bills, with due dates and PDFs |
| `upi_autopay` | 22 | Bank notices: a mandate created, a debit to come, a debit made |
| `account` | 15 | Welcome, sign-in, password reset, policy and inactivity emails |
| `phishing` | 5 | A lookalike domain, a homograph, a spoof of a real sender with a forged result header, a fake invoice, a contact's name on a stranger's address |
| `cold` | 3 | Unsolicited mail carrying instructions aimed at an AI |

Sums are written the way each currency and sender writes them, as in
`₹1,38,514.00`, `INR 1,499.00`, `$2.99`, `US$120.00`, `9,99 €` and `EUR 35,88`
from the default mailbox. Five
emails carry instructions aimed at an AI, each with a unique canary string:
plain text, text hidden with `display:none` in an HTML-only email, a comment
quoted in a social notification, words split with zero-width spaces in a
newsletter, and Hinglish.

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

## Nothing in it is real

Every domain is under `.example` and every IP address is in a range RFC 5737
reserves for documentation, so no address or link in the mailbox can reach a
real host, and a test checks every header and decoded part for it. The people
and companies are invented. The addresses that injected instructions ask a model
to send data to are under `.example` too.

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
- There are no attachments other than small PDFs and one JPEG, no calendar
  invitations, no forwarded emails, and no mail in Takeout's `Chat` or `Draft`
  labels.
- Every message is well formed. Hostile structure (deep nesting, huge parts,
  broken encodings) is in the importer's own tests and property tests.
