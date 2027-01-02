# Design note: the inbox features

Status: design, 26 Nov 2026. The `.mbox` import, the parser and the mail store
are built (`src/quietpost/inbox/`, 3 Dec 2026), and so are the signals
(`inbox/signals.py`, 7 Dec 2026, described in [signals.md](signals.md)) and the
part of the audit that needs no model (`src/quietpost/audit/`, 23 Dec 2026,
described in [audit.md](audit.md)). `quietpost import`, `quietpost sync` and
`quietpost demo` run them, the API serves the results, and the
[Audit page](pages/audit.md) shows them. `quietpost check-audit` measures them on
your own mail, and `quietpost delete-mail` deletes the store. The guard on outbound
connections and its record, the check of the drive's encryption, and the read-only
sync with a mail server are built too (24 Dec 2026). So is the Reader (`src/quietpost/reader/`,
25 Dec 2026, described in [reader.md](reader.md)), which nothing calls yet, and the part of the
replies behind the page (`src/quietpost/replies/`, 31 Dec 2026, described in
[replies.md](replies.md)). The rest isn't built.
[THREAT_MODEL.md](../../THREAT_MODEL.md) covers what Quietpost enforces today. This note says what
the inbox features will store, how their modules fit together, and the rules
each part must keep, so that each part can be built and tested on its own.

## What Quietpost stores today

`quietpost init` puts the config file and the data folder in the user's own
folders: `AppData\Local\quietpost` on Windows, `~/Library/Application
Support/quietpost` on macOS, and `~/.config/quietpost` for the config and
`~/.local/share/quietpost` for the data on Linux. The workspace is
`~/Quietpost`.

| File | Contents |
|---|---|
| `quietpost.yaml`, in the config folder | Settings. `api_key` and `model_server_api_key`, when set here, are plain text. |
| `quietpost.db`, in the data folder | SQLite, table `episodes`: each chat turn, with its session, role, text and time. |
| `chroma/`, in the data folder | Two Chroma collections: `cortex_semantic`, with facts about you and the chunks of documents that `doc_search` indexed, and `cortex_procedural`, with the tool sequences of successful runs. |
| `connections.db`, in the data folder | The [record of outbound connections](#the-record-of-connections). |
| `tasks.db`, in the data folder | Background task results, only with `task_store: sqlite`. By default they stay in memory. |
| The workspace | The files the agent reads and writes. |

Logs go to standard output, not to a file. Traces and metrics are exported only
when `telemetry_enabled` is on, and aren't stored.

## What the inbox features will store

Everything below goes into one new SQLite database, `inbox.db`, in the data
folder (`inbox_path` puts it elsewhere), except the email chunks for Ask, which
go into Chroma.

| Data | Why it's kept |
|---|---|
| One row per message: where it came from (the `.mbox` file and byte offset, or the IMAP folder, its UIDVALIDITY and the UID), the Message-ID, thread, date, sender, recipients and subject, the addresses in `Reply-To`, the list headers (`List-Unsubscribe`, `List-Unsubscribe-Post`, `List-Id`, `Precedence`) and `Auto-Submitted`, the `Authentication-Results` headers in order, up to 20, the size, and the names and sizes of attachments | Every analysis, and the link from each figure back to its email |
| The message's text: every text part in order, and of a part that comes in several versions the plain one, or the text of the HTML one with the markup removed | Search, the Reader, Ask, and showing the email |
| Marks on that text: where a link in the HTML starts and ends, its address (cut at 300 characters), the site it goes to and the site its words name when that is another one; where an image was, with its description or file name and its site; and which text the email hides from its reader. When the plain version is kept, one link for each site that only the HTML version links to | Showing where a link goes, what wasn't loaded and what was hidden (I6) |
| A full-text index (SQLite FTS5) over sender, subject and text | Search and Ask |
| Where the mail came from: for each IMAP folder the address you sign in with, the server, the folder's name and its UIDVALIDITY, and for each `.mbox` file its path, size and the offset reached | Resuming an import or a sync without reading everything again |
| Signals per message (who sent it, replied to or not, the receiving server's SPF, DKIM and DMARC results, lookalike domain or copied name, account email, text aimed at an AI), computed again after each import ([signals.md](signals.md)). The audit's results aren't stored; they are worked out from these when asked for | The audit |
| The Reader's results (subscriptions, bills, deadlines), each with its message and the text that supports it | The source beside every figure |
| The public breach catalogue's entries that name a site (name, domain, date, number of accounts, kinds of data), with the date it was downloaded | Matching breaches on this machine |
| Entries you took off the list of people waiting: a hash of the message and the time | Keeping them off the list, also when a newer export is read |
| Replies that you are writing: your note, the text as it was written and as you left it, and the address you chose | Going on with a reply later. Deleted with the email that it answers |
| Proposed actions that wait for your click, and what you decided | The approval queue |
| The results of the attack drill | The Trust page |
| Email text in chunks, with their embeddings, in a Chroma collection of its own, apart from the facts about you | Ask's retrieval |

The password for the mail server is kept in the operating system's keyring (Windows
Credential Manager, the macOS keychain, or the Secret Service on Linux). It
never goes into a config file, a log or a model's context. `inbox/password.py` asks
for the system's own keyring by name: the `keyring` library would also take one that
another package brings, and some of those write passwords to a plain file. On Windows
the entry stays on this computer and doesn't follow a company account to others.
Without a keyring, or with `--no-save`, the password is asked for on each sync.

Not kept: attachment contents, images and other remote content, the HTML of a
message, and mail you haven't imported.

## Encryption at rest

The store is plain text. On a lost laptop, what protects it is the encryption of
the drive ([ADR-007](../architecture-decisions/ADR-007-encryption-at-rest.md)).
`quietpost doctor` says what the system tells about the drive that holds the data
folder, and how to turn encryption on. `quietpost import` and `quietpost sync` say so
too, unless the system confirms that the drive is encrypted. The check is `trust/disk.py`. It needs no
administrator rights and counts a drive as encrypted only on a plain yes:

| System | What it reads | Counts as encrypted |
|---|---|---|
| Windows | The value behind File Explorer's lock icon, `System.Volume.BitLockerProtection`. Microsoft doesn't document its values; Windows itself has a name for each, and a test compares them. | On and Locked. Not Suspended or Waiting for activation, because the key can then be read from the drive, and not a drive that is still being encrypted. |
| macOS | `fdesetup status`, for a folder on the startup disk | FileVault on, with no encryption still in progress |
| Linux | The devices below the file system, in `/sys` | dm-crypt (LUKS among them) below everything that is written, through LVM, RAID and Btrfs. dm-verity and dm-integrity use the same names and don't count: they check data and don't encrypt it. |

Anything else is "doesn't say": a network drive, ZFS, a second disk on macOS, WSL and
containers, which don't see the computer's own drive. It can't see encryption by other
means either, such as a drive that encrypts itself or VeraCrypt on Windows, and a virtual
machine can't tell that its disk is a file on another computer.

Checked on real systems: Windows 11 Home on a drive that BitLocker knows nothing about,
where Windows gives no value, and WSL. CI makes a real LUKS volume and a plain one and
compares them. An encrypted Windows drive and macOS weren't available, so what those
systems answer is faked in the tests.

## Reading a mailbox from its server

`quietpost sync you@gmail.com` reads the last 12 months of a mailbox over IMAP
(`--months` or `--all` for more) and then keeps the store like the mailbox: a later sync
reads what is new, takes out what was deleted or moved to the trash, and brings the labels
up to date. `inbox/imap.py` is the connection and `inbox/sync.py` decides what to read.

The client can only read. It has seven commands: `CAPABILITY`, `LOGIN`, `LIST`,
`EXAMINE`, `UID SEARCH`, `UID FETCH` and `LOGOUT`. One function writes to the server, and it
refuses anything else, and any line with a line break inside, because a folder's name comes
from the server. Python's `imaplib` isn't used: it can also store, copy, move and expunge.
The command prints how often it sent each one.

The password goes to the right server or nowhere. The connection is encrypted from its
first byte and the certificate is checked before the password is sent. `--no-tls` works only
for a server on this computer. The password is typed into a terminal; a program that runs the
command can't pass it in. The connection goes through the guard, so it is in the record.

A sender can write any header, `X-Gmail-Labels: Sent` among them, so the
labels and the thread of a synced email come only from the server's own answers.

| | Gmail | Other servers |
|---|---|---|
| What is read | The All Mail folder, which has every email once and leaves out spam and trash | Every folder but spam, trash and drafts, found by the server's marks (RFC 6154) or their usual English names |
| Labels | Gmail's own (`X-GM-LABELS`), named as in its export | Inbox or Sent, from the folder |
| An email in two folders | Doesn't happen | Stored once, the Sent folder's first |

What to read is worked out from what the store has, by the number that the server gives each
email (UID). A sync that was stopped therefore goes on where it stopped. When a folder's
UIDVALIDITY changes, the numbers mean other emails, and the folder is read again. When the
server says that it left emails out of an answer, nothing is taken out of the store.

Attachments stay on the server. Of an email over 128 KB, the sync asks for its structure,
then for the headers of every part and the contents of the parts that hold text. It puts them
together as the same email with the attachments' contents cut out, and the usual parser reads
that. The size of an attachment is then worked out from its encoded length, and can be off by
a few bytes. Where the server's description doesn't fit what the parser sees, the email is
read whole. This matters because Gmail limits IMAP downloads to
[2,500 MB a day](https://support.google.com/a/answer/1071518). When a server refuses 20 emails
in a row, the sync stops, keeps what it has, and can go on later.

An email that is gone from the server leaves the store's file. SQLite is told to
overwrite what it deletes, and the full-text index is merged, which drops the words. The merge
took 1.5 s for 20,000 emails and 11 s for 60,000, in a test with made-up text.

Checked on 24 Dec 2026, on made-up mail only: against [GreenMail](https://greenmail-mail-test.github.io/greenmail/)
2.1.18, with a recorder between the two that keeps every byte sent
(`tests/integration/test_greenmail.py`), and against a server written for the tests that has
Gmail's extensions. The audit of a synced mailbox is the same as of its `.mbox` export.

Run on one Gmail mailbox on 24 Dec 2026, with one month of mail. It signed in with an app
password and read the month. By the client's own count it sent `LOGIN`, `CAPABILITY`, `LIST`,
`EXAMINE`, `UID SEARCH`, `UID FETCH` and `LOGOUT`. Not checked on Gmail: a later run that reads
only what is new, a comparison with the Takeout export, and whether the findings are right.

Not supported: STARTTLS, OAuth (which Outlook.com needs), names and passwords with letters
outside ASCII, and a proxy.

## Deleting the mail

`quietpost delete-mail` shows what the store holds, asks, and deletes `inbox.db` with the
files SQLite keeps beside it. The full-text index, the signals, the breach list and the
entries you dismissed are in that file, so they go too. It also deletes copies that an
interrupted `check-audit` left in the temporary folder, and the saved password for the mail
server. It keeps memory, the record of connections and the export file, whose path it prints. When Ask is built, its Chroma
collection will go the same way.

- It refuses while another program has the store open, because an import would go on
  writing to the deleted file on Linux.
- It refuses a file that isn't a mail store, so a wrong `inbox_path` can't cost you
  another file. A store too damaged to read is deleted.
- A running `quietpost serve` answers "no mail" from then on. The lists it already made
  stay in its memory until it stops.
- A folder that you gave to `check-audit --keep` is yours to delete.

SQLite marks the space of deleted rows as free and leaves their contents in the file, and
the full-text index keeps the words. So when a new file takes the place of an earlier one
(`import --replace`, or another export at the same path), the store is rewritten before the
first new email. Without that, 918 of 1,256 lines that only the removed mail had could still
be read in the file, in a test with 2,000 made-up emails.

Deleting a file doesn't overwrite it. Its contents can be on the drive until the space is
used again, and a backup may have a copy. On an encrypted drive, reading them takes the key.
Deleting the data folder removes everything Quietpost stored.

## How the parts fit

1. Import. `inbox/mbox.py` reads a Google Takeout `.mbox` file where it is,
   without copying or changing it, and parses a large one in up to four
   processes. `inbox/sync.py` reads a mailbox from its server, read-only (I2).
   Both parse with `inbox/mime.py`, which applies the limits below, and write
   through `inbox/store.py`. The store holds one mailbox: the same mailbox from a
   second place would count each email twice, so both commands ask for `--replace`
   first.
2. Signals and the audit. `inbox/signals.py` and the `audit/` modules are
   plain code: people waiting on you, newsletters you never open, who has your
   data, and breach matches. They need no model.
3. The Reader ([reader.md](reader.md)). `reader/` reads one email per model call, with no
   tools (I1), and the model's output must match a schema. Code finds the sums and dates, and
   the model only says what each one is, so it can't invent one (I5).
4. Replies ([replies.md](replies.md)). `replies/` turns your note into an answer to one
   email, with a model call that has no tools (I1), and code compares the result with the note
   and the email. Nothing sends it.
5. Ask. `ask/` finds the emails with code (full-text search and
   embeddings). The model then answers from them with no tools and cites them.
   The tool-using chat agent never receives email text and has no inbox tools.
6. Trust. `trust/` holds the guard on connections and its record (I4), the
   approval queue (I8), the tripwires, and the attack drill.

The proposed layout:

```
src/quietpost/
  inbox/       mbox.py  imap.py  sync.py  large.py  password.py  mime.py
               html_text.py  letter.py  store.py  signals.py
  audit/       threads.py  waiting.py  mailings.py  footprint.py  breaches.py
               risky.py  check.py
  reader/      view.py  values.py  reader.py  grounding.py
  replies/     facts.py  contacts.py  language.py  checks.py  greeting.py  write.py  address.py
  ask/         retrieve.py  answer.py
  trust/       guard.py  ledger.py  watch.py  disk.py  approvals.py  tripwires.py
  gauntlet/    attack emails, and the code the drill runs them with
  mail_cli.py  the commands quietpost import, delete-mail and demo
  sync_cli.py  the command quietpost sync
  check_cli.py the command quietpost check-audit
  terminal.py  showing an email in a terminal
  api/routes/  inbox.py (the audit too)  replies.py  connections.py  ask.py  trust.py
ui/src/app/    today/  audit/  ask/  trust/  settings/
```

Every model call ends in one of two classes: `OllamaProvider` in
`models/provider.py` or `OpenAICompatibleProvider` in `models/openai_compat.py`.
Both call the check for I1 in `models/origin.py` before they send anything, so a new
code path can't skip it.

## The record of connections

`trust/guard.py` builds every HTTP client that Quietpost uses, and opens the connection to
the mail server. A client gets a route, which
says what it is for and where it may connect: one host and port, public addresses only, or
addresses on this computer and the local network only. The rule is applied where the
connection is made. The guard looks the host up, checks every address, adds an entry to the
record, and connects to an address that it checked. So a name that points somewhere else a
moment later changes nothing, and a connection that can't be recorded isn't made.

| What for | Where it may go |
|---|---|
| `model`: the model server | The host and port in the settings, and only while every address of that host is on this computer or the local network |
| `mail`: `quietpost sync` | The server that you name, or Gmail's for a Gmail address. Only this computer, when the connection isn't encrypted |
| `web-page`: `web_fetch` | Public addresses |
| `breach-list`: the list of known breaches | haveibeenpwned.com, port 443 |
| `https-check`: `quietpost doctor --online` | example.com, port 443 |
| `traces`: the export of traces and metrics, off by default | The collector in the settings. It is recorded once, when the export starts: gRPC opens its own sockets, and again when they drop. |
| `other`: anything that isn't one of these clients | Recorded and not stopped (see below) |

With a proxy in the system's settings, the guard checks and records each request, and lets
the client connect to the proxy only. The proxy looks the name up again, so its choice of
address isn't checked.

The record is `connections.db`, a file of its own in the data folder. An import can then
never hold up a connection, and deleting the mail keeps the record. Each entry has the time,
the host, the port, the address, the purpose and whether it was refused, and a hash of these
and of the entry before it. An entry that was changed or removed later shows, also one that
was removed from the end. This catches a damaged file and an edit by hand. It doesn't stop
someone who can write the file from computing all the hashes again, or from deleting it.

Not in the record:

- connections to this computer, because nothing leaves by them. A refused one is recorded.
- name lookups. The operating system's resolver makes them.
- what other programs connect to, Ollama among them.

While `quietpost serve` runs, `trust/watch.py` also notices TCP connections that don't come
from the guard, such as those of a plugin, and records them as `other`. They aren't stopped,
because a plugin is your choice. On Windows, Python's audit events don't report the
connections of asyncio, so the watcher wraps that call. It can't see sockets that a library
opens in C, and it can't see UDP. The server runs on asyncio's own event loop for this
reason; uvloop connects in C.

## Limits on hostile mail

The limits are in `Limits` in `inbox/mime.py`, with the defaults below, and
are tested with oversized and deeply nested messages. They aren't settings:
nobody has needed another value yet.

- A message over 50 MB is skipped and counted, not parsed.
- The parser stops after 20 levels of MIME nesting or 500 parts. Before it
  builds the message, it counts the lines that look like MIME boundaries and
  stops at four times the part limit, so a message of many tiny parts never
  becomes hundreds of thousands of objects.
- At most 1 MB of text is kept per message, cut on a character boundary. The
  Reader sends the model about 9,000 characters at most, and its result records when
  the text was cut.

Most of a mailbox is attachments and the HTML of newsletters, and Python's email
parser goes through both line by line. So the contents of a part of 4 KB or more are
cut out before the message is parsed, and put back where they are read. If the
parser then finds a cut anywhere but as the whole contents of one part, the
message is read again without cuts. A sender therefore can't use this to show a
mail program text that Quietpost doesn't see. A property test compares the
result with a plain reading of generated messages. On 23 Dec 2026 the parser was
also compared with the one before it, on 310,835 messages of the public
collections and test mailboxes, and every stored field was the same.

The HTML of an email is read by `inbox/html_text.py` and not by Python's own
`html.parser`, for two reasons:

- Time. On Python 3.13.1, 20 KB of `<a <a <a` took the standard parser 19 seconds,
  four times as long for each doubling, so one email could stop an import. The
  reader goes through its input once. The tests give it 28 kinds of hostile markup.
- What it sees. A message whose `<head>` never ends was stored without its text, and
  other malformed tags were read differently from a browser. A sender could have used
  either to show words that Quietpost doesn't have. The reader splits text and tags as
  the HTML standard says, and where that would take a whole browser it keeps more than
  a browser shows, never less. On 23 Dec 2026 it was compared with Chromium's parser on
  12,000 pieces of made-up markup. It missed no words: in one piece it lacked a stray end
  tag that Chromium shows as text, and inside `<xmp>` it decodes `&amp;`, which Chromium
  doesn't.

It recognises text hidden by an element's own `style` or `hidden` attribute. Text hidden
by a style sheet, by its colour or by its size isn't marked, though it is kept.

## The rules

| Rule | Where it's enforced | How it's tested |
|---|---|---|
| I1. A model call that contains text from outside (an email, a page, a file) gets no tool schemas. | Built: each `Message` says who wrote its text, and `models/origin.py` raises an error for a call with outside text and tools, before anything is sent. | `tests/security/test_outside_text.py` sends outside text with tools through both clients, runs the whole agent on a model that does what a planted text says, and looks for that text in every request. |
| I2. The mailbox is opened read-only, with `EXAMINE` and `BODY.PEEK`, and no command that changes it is sent. There is no code that sends mail. | Built: `inbox/imap.py` ([ADR-005](../architecture-decisions/ADR-005-read-only-mailbox.md)) | `tests/unit/test_imap.py` and `test_sync.py`, with a server that keeps every command and fails on one outside a fixed list. `tests/integration/test_greenmail.py`, with a recorder in front of another project's server, compares every folder and flag before and after. |
| I3. Models run on this machine or the local network. | Built: see THREAT_MODEL.md. | |
| I4. Outbound connections go only to your mail server, the local model server, the breach catalogue's host, unsubscribe links you approved, and addresses you wrote. Each one is recorded in the ledger. | `trust/guard.py`, in the HTTP clients and the IMAP connection. Built for the clients there are. | `tests/security/test_network_gate.py` runs the app and fails on any other host, or on a connection that isn't in the record. `tests/security/test_airplane_mode.py` imports and audits a mailbox with the network taken away. |
| I5. Every number, date and name the Reader returns appears in its email, or it is dropped. | Built: `reader/values.py` finds the values and `reader/grounding.py` checks the model's answer | `tests/unit/test_reader.py`, with a mocked model that returns invented values and any other JSON, and property tests of the values in `tests/unit/test_reader_values.py` |
| I6. Text from an email is shown as quoted sender content, never in Quietpost's own voice. It loads nothing remote, and links show their real domain. | `inbox/html_text.py`, `inbox/letter.py`, the UI's envelope and its Content-Security-Policy. Built for the Audit page. | `tests/unit/test_html_text.py`, `tests/unit/test_inbox_api.py`, browser checks, and the existing test of the policy. |
| I7. Memory learns only from your own words, so email text never becomes a fact about you. | `memory/semantic.py`, built for chat | The existing tests, plus fixtures made of email text. |
| I8. Anything that goes out or can't be undone needs your click, and the approval shows exactly what will happen: the URL to be opened, or the request to be saved. | `trust/approvals.py` | Tests that no action runs without an approval record. |
| I9. Tools reach only the workspace, and generated code runs in the sandbox. | Built: see THREAT_MODEL.md. | |
| I10. No telemetry, with Chroma's own telemetry setting switched off in code. | `memory/chroma.py` | `tests/security/test_airplane_mode.py`: Chroma's clients are made in one place, with telemetry off, and memory works without a network. |
| I11. Microphone audio is recorded only while you hold the button, transcribed on this machine, and never stored. Nothing is sent until you send it. | The push-to-talk route and its UI | A fake transcriber in unit tests, and a socket test that shows no connection during a transcription. |

[ADR-006](../architecture-decisions/ADR-006-no-tools-while-reading-mail.md)
explains I1 and the split between the Reader, Ask and the chat agent.

## Out of scope

- Sending, deleting, moving or flagging mail.
- Opening attachments.
- Outlook.com and other accounts that need OAuth. Gmail works through a Takeout
  file, or through IMAP with an app password.
- A model server on the internet (I3).
