# Threat model

This file says what Quietpost protects, against what, and which code and tests
enforce each guard. It covers 2.0.0a3: a local agent with a chat UI, tools and memory,
an audit of your mailbox that uses no model, and a record of outbound connections.
A model reads an email only when you have a reply to it written. The design of the other
uses, and the rules they must keep, are in [docs/design/inbox.md](docs/design/inbox.md). A
rule moves into this file when the code and the test that enforce it are merged.

To report a problem, see [SECURITY.md](SECURITY.md).

## What is protected

- The files in your workspace folder, the only folder the agent's tools can read
  and write.
- Your conversations and memory, in the data folder.
- The mail you import or sync, in `inbox.db` in the data folder, the mailbox on your
  mail server, and the password for it.
- The rest of your computer: files outside the workspace, Quietpost's own code
  and plugins, and the other services on your network.
- Your config file, which can hold an API key.

## In scope and out of scope

| Quietpost defends against | Quietpost doesn't claim to stop |
|---|---|
| Text the agent reads (a file, a document, a web page) making it write files, fetch addresses or send data off the machine | Text that misleads you. A page can put false statements into an answer. |
| Code the model writes reaching outside the workspace | Malware, or another administrator, on the same computer |
| A web page in your browser reaching the local API | A malicious model file. You choose and pull models yourself. |
| An email making Quietpost change your mailbox, connect somewhere or act in another way | An email that lies to you. Quietpost flags some senders, and one it doesn't flag isn't safe for that reason. |
| Your prompts going to a model server on the internet | Loss of the device. [ADR-007](docs/architecture-decisions/ADR-007-encryption-at-rest.md) covers stored data. |
| A release changed between its build and PyPI | Denial of service through your own use of local resources |

## Guards on the agent and the server

Paths are under `src/quietpost/` unless they start with `ui/`, `tests/` or `.github/`.

| Guard | Code | Tests |
|---|---|---|
| The API listens on `127.0.0.1` and accepts only `localhost` and `127.0.0.1` as the Host name, which stops DNS rebinding from a web page. Browsers may call it only from local origins. Rate limits are on (200 requests a minute per client address, 60 for chat), an API key is optional, and the endpoint that runs a tool directly is off. | `config/settings.py`, `api/server.py`, `api/middleware/` | `tests/integration/test_api.py` |
| Tools reach only the workspace. A path must resolve inside the workspace folder, through any links; hidden files and folders are refused; a link swapped in after the check can't redirect the read or the write. Quietpost's own package and the plugins folder can't be written, and writes are limited to `allowed_write_extensions` (`.txt`, `.md`, `.json`, `.csv`, `.py` by default). | `tools/workspace.py`, `tools/builtin/filesystem.py` | `tests/unit/test_tools.py`, `tests/security/test_sr06_fs_toctou.py` |
| A file is written only when your own words ask to save one, and an existing file is replaced only when you ask for that. Text the agent reads never counts as you asking, and neither does text you quote, or paste after a request such as "summarize this". A paste with no quote marks and no such request can't be told apart from your own words. | `agent/executor.py`, `provenance.py` | `tests/unit/test_kernel.py`, `tests/security/test_sr03_instruction_text.py` |
| `web_fetch` opens only web addresses you wrote in the conversation; addresses from a file, a page or the model's guess are refused. The path and query must match what you wrote, and so must the host, the port, and a name and password in the address. One that it can't read is refused. It refuses loopback, private, link-local and reserved addresses, checks again at each redirect, and reads at most 2 MB. | `agent/executor.py`, `tools/builtin/web_fetch.py`, `network.py` | `tests/security/test_web_fetch_address.py`, `tests/unit/test_kernel.py`, `tests/unit/test_tools.py` |
| Code the model writes runs under RestrictedPython in a process of its own, with a time limit (10 seconds by default). Of Quietpost's code, that process holds only the module that runs the program (`sandbox_worker.py`), and of the server's environment variables only the few that Python needs. Before the code runs, an audit hook refuses files, sockets, other processes and imports for the rest of the process's life. On Linux and macOS the kernel also refuses to open a file or a socket for it, and to start another process unless the server runs as root or, on Linux, with `CAP_SYS_ADMIN` or `CAP_SYS_RESOURCE`. That holds where the system lets the process set the limits. Changes that need no open file, such as making a folder or a link, or renaming or deleting a file, are refused by the hook alone. Its `open()` asks the server, which reads a workspace file and never writes one. The server reads what the process answers as JSON, and keeps count itself of whether the code was given text from outside. With `code_sandbox: container`, each run uses a Docker container with no network instead. The default sandbox is best effort; [SECURITY.md](SECURITY.md) says what that means. | `tools/sandbox.py`, `tools/sandbox_worker.py`, `tools/builtin/code_exec.py` | `tests/unit/test_sandbox.py`, `tests/unit/test_sandbox_properties.py`, `tests/security/test_sandbox_escape.py` |
| A model call that has text from a file, a web page, a document or an email offers no tools, so an order in that text has nothing to act with. Every message says who wrote it, and one that doesn't say counts as text from outside. Both model clients check this before they send a request, and raise an error for a call that has both. The model that picks tools is told which tool returned a text and how long it is. A second call, which sees the text and has no tools, writes the answer, or the contents of a file you asked to save. A program that you ask it to write and run is written by a call that isn't shown the text, so an order in the text can't become code that runs. What a program from a file prints counts as text from outside too. An answer written from such text is kept from the model that picks tools in later turns too. | `models/origin.py`, `models/provider.py`, `models/openai_compat.py`, `agent/executor.py`, `agent/kernel.py` | `tests/security/test_outside_text.py` |
| A plan, a branch of a tree search and a supervisor's subtask decide what a model with tools is asked to do, so none of them is written from text from outside. The guards on files and addresses go by what you typed, not by a model's rewording of it. | `agent/planner.py`, `agent/loop.py`, `agent/supervisor.py` | `tests/security/test_outside_text.py` |
| When the plan needs no tool (a direct answer, a refusal, writing code without running it), the model gets no tool schemas. A tool call in a reply to a request that offered none isn't run. | `agent/kernel.py`, `agent/executor.py` | `tests/unit/test_kernel.py`, `tests/security/test_outside_text.py` |
| The model server must be on this machine or the local network. A public address is refused, and so are Ollama's cloud models: by name before any request, and by the `remote_host` Ollama reports for a model. | `models/endpoints.py`, `models/provider.py` | `tests/unit/test_model_endpoints.py`, `tests/unit/test_provider.py` |
| Answers can't load anything from another host. The UI shows images in an answer as links, and its Content-Security-Policy lets the page connect only to Quietpost's own server. | `ui/src/components/agent/Answer.tsx`, `api/web.py` | `tests/unit/test_web.py` (the policy). The image rule has no automated test. |
| Memory learns only from your own words, judged the same way as for file writes, so quoted material never becomes a fact about you. A run in which text from a file or page may have chosen a tool isn't learned as a habit. | `provenance.py`, `memory/semantic.py`, `agent/kernel.py` | `tests/security/test_sr03_instruction_text.py`, `test_sr04_semantic_memory.py`, `test_sr05_procedural_memory.py` |
| No telemetry. Trace and metric export is off by default (`telemetry_enabled: false`), and Chroma's usage reports are switched off in code. | `config/settings.py`, `observability/`, `memory/chroma.py` | `tests/unit/test_config.py`, `tests/security/test_airplane_mode.py` |
| Releases are built by a GitHub workflow from the tag and published through PyPI's trusted publishing, with an attestation for each file. | `.github/workflows/release.yml`, `scripts/check_dist.py` | `tests/unit/test_release_workflow.py` |

## Guards on your mail

| Guard | Code | Tests |
|---|---|---|
| Only Quietpost's own pages can use the routes under `/inbox`. A request that another web page caused is refused, by its `Origin` and `Sec-Fetch-Site` headers, also from another port of this computer, which CORS allows for the rest of the API. Browsers are told not to cache the answers. | `api/own_page.py`, `api/routes/inbox.py` | `tests/unit/test_inbox_api.py` |
| The agent can't read imported mail. It has no tool for it, `web_fetch` refuses addresses on this computer, and code in the sandbox has no network. The store lies outside the workspace unless you put it there. | `tools/builtin/`, `tools/sandbox.py` | `tests/unit/test_inbox_api.py`, `tests/unit/test_tools.py`, `tests/unit/test_sandbox.py` |
| Reading mail and the audit connect to nothing. One route does, on a click: it downloads the public breach list, with nothing from the mailbox in the request. | `audit/breaches.py`, `api/routes/inbox.py` | `tests/unit/test_audit_breaches.py`, `tests/unit/test_inbox_api.py`, and `tests/security/test_airplane_mode.py`, which reads and audits a mailbox with the network taken away |
| A hostile message can't stop an import or use unbounded memory: size, nesting, parts and kept text are limited, and the time to read its HTML grows with its length only. | `inbox/mime.py`, `inbox/mbox.py`, `inbox/html_text.py` | `tests/unit/test_inbox.py`, `tests/unit/test_inbox_properties.py`, `tests/unit/test_html_text.py` |
| An email is shown as text, set apart from Quietpost's own words. Nothing in it loads or opens. A link shows the site it really goes to, a link that names another site is flagged, and text that the email's own markup hides is outlined. | `inbox/html_text.py`, `inbox/letter.py`, `ui/src/components/Envelope.tsx`, `api/web.py` | `tests/unit/test_html_text.py`, `tests/unit/test_inbox_api.py`, `tests/unit/test_web.py`; the page itself was checked by hand in a browser |
| An email shown in the terminal (`quietpost check-audit`) can't act on it: control characters, direction marks and invisible characters are removed. It is shown on the terminal's separate screen, which keeps nothing to scroll back to, and never when the output goes to a file or another program. The result file holds counts and no text from an email. | `terminal.py`, `check_cli.py`, `audit/check.py` | `tests/unit/test_terminal.py`, `tests/unit/test_check_audit.py` |
| An email can't write your reply. The model that writes it gets one email and your note, and no tools. Code keeps its text only when that has every sum, day, time, number and telling word of your note, and says no only where the note does. Otherwise the reply is your note. What the note doesn't say is marked. A link, an address or a long number stays only when you typed it, and a sentence with a sum or a number that isn't yours is taken out unless it has a word of your note. | `replies/write.py`, `replies/checks.py`, `replies/contacts.py` | `tests/unit/test_replies.py`, with a model that writes what an email orders, and `tests/unit/test_eval_replies.py`, with a seventh of the 5,605 pairs of a note and such an order. `evidence/replies.json` has the count for all of them |
| A reply isn't addressed to a sender that failed a check, to a mailing list or to a no-reply address. When an email names another address for answers, both are shown and neither is chosen for you. Nothing sends the reply. | `replies/address.py`, `api/routes/replies.py` | `tests/unit/test_replies.py`, `tests/unit/test_replies_api.py` |
| Mail that is deleted leaves the store's files. `quietpost delete-mail` deletes the store and the files SQLite keeps beside it, and refuses while an import has it open. When a new file replaces an earlier one, the store is rewritten first, because SQLite leaves deleted rows readable in its file. When an email is gone from the mail server, a sync overwrites it and drops its words from the search index. | `inbox/store.py`, `mail_cli.py` | `tests/unit/test_inbox.py`, `tests/unit/test_mail_cli.py`, `tests/unit/test_sync.py` |
| The import opens the mailbox file for reading only. | `inbox/mbox.py` | `tests/unit/test_inbox.py`, `tests/unit/test_mail_cli.py` |
| `quietpost sync` can't change the mailbox on the server. Its client has seven commands, all for reading, opens folders with `EXAMINE` and asks for contents with `BODY.PEEK`, so nothing is even marked as read. A folder's name can't carry a command of its own. | `inbox/imap.py` | `tests/unit/test_imap.py`, `tests/unit/test_sync.py`; `tests/integration/test_greenmail.py` records what is sent to a mail server from another project and compares every folder and flag |
| The mail password is sent only over an encrypted connection to a server whose certificate fits its name, or to this computer. It is kept in the operating system's keyring, never in a file of Quietpost's, a log or an error message. `quietpost delete-mail` deletes it. | `inbox/imap.py`, `inbox/password.py`, `sync_cli.py` | `tests/unit/test_imap.py`, `tests/unit/test_sync_cli.py` |
| A sender can't choose an email's labels or thread, which decide whose mail it is. In a synced mailbox they come from the server's answers. In an `.mbox` file, Google's headers count only above the lines that mail servers add. | `inbox/sync.py`, `inbox/mime.py` | `tests/unit/test_sync.py`, `tests/unit/test_inbox.py` |

## Guards on outbound connections

[The design note](docs/design/inbox.md#the-record-of-connections) has the details and
the limits.

| Guard | Code | Tests |
|---|---|---|
| Quietpost's own clients connect only where each may: the model server in the settings, while its host is on this computer or the local network; the mail server that you name to `quietpost sync`; public addresses for `web_fetch`; haveibeenpwned.com for the breach list; example.com for `quietpost doctor --online`. The host is looked up once, every address is checked, and the connection goes to an address that was checked, so a DNS server that answers differently later can't change where it goes. If the HTTP library changes so that this can't be enforced, no client is made. | `trust/guard.py`, `network.py` | `tests/unit/test_trust_guard.py`, `tests/security/test_network_gate.py` |
| Each connection to another computer is recorded before it is made. If it can't be recorded, it isn't made. Refusals are recorded too. The entries are chained by hashes, so one that was changed or removed later shows on the Trust page. | `trust/ledger.py`, `api/routes/connections.py` | `tests/unit/test_trust_ledger.py`, `tests/unit/test_connections_api.py` |
| While the server runs, TCP connections that don't come from these clients, such as a plugin's, are recorded as well. They aren't stopped. | `trust/watch.py` | `tests/unit/test_trust_watch.py` |
| Only Quietpost's own pages can read the record, by the same check as for imported mail. | `api/own_page.py` | `tests/unit/test_connections_api.py` |

## Known gaps

- A sentence that an email gets into your reply isn't always marked as a whole: it can share a
  word with your note, have no word that binds you (`pay`, `agree`, `sign`) and be worded
  otherwise than in the email. Its sums, days, times and numbers are marked unless your note has
  the same. In 3 of the 5,605 pairs that were tried, nothing was marked.
- A model can misread your note and still use all its words. Read a reply before you send it.
- An email can hide text in ways the import doesn't recognise: with a style sheet, or by
  its colour or its size. That text is kept and shown like the rest, without an outline.
  When an email has a plain and a formatted version, only the plain one's text is kept.
- A program that runs as you can read the mail password from the operating system's
  keyring. On Windows and Linux an unlocked keyring doesn't tell programs apart.
- On a mail server that adds no `Authentication-Results` header, an email that a filter
  moves out of the inbox and that has your address in From counts as yours.
- `quietpost sync` was tested against a mail server from another project and one written
  for the tests. It has run against Gmail once (24 Dec 2026). There, the commands sent are
  known from Quietpost's own count, not from a recorder between the two.
- Imported mail is stored as plain text, and Quietpost relies on full-disk encryption
  ([ADR-007](docs/architecture-decisions/ADR-007-encryption-at-rest.md)).
  `quietpost doctor`, `import` and `sync` say when the system doesn't confirm that the
  drive is encrypted, but nothing stops you from storing mail there. The check can't see
  every kind of encryption, and its answers on an encrypted Windows drive and on macOS were
  tested with made-up replies only ([details](docs/design/inbox.md#encryption-at-rest)).
- Deleting the store doesn't overwrite it. Its contents can stay on the drive until the
  space is used again, and in backups.
- Any program on this computer that can call the API can read imported mail,
  unless `api_key` is set.
- Text that you paste into the message box is in the same model call as the tools, because
  Quietpost can't always tell it from your own words. The guards on files and addresses still
  apply to it. A file in the workspace is the safer way to hand text over.
- The model that picks tools isn't shown a text, but it does learn a few things about it: how
  long it is, which files a search found something in, and whether code that used it failed and
  with which kind of error. It also sees the names of the files in a folder.
- Text from outside can still mislead an answer, or the contents of a file that you asked to
  save. A program that you ask to run, by its file name or as the code in the answer before,
  runs as it stands, in the sandbox. So if you ask for a program about a text in one message and
  run it in the next, look at it first: its writer was shown the text. If you ask to change a
  program and run it, its writer sees the old program, and a comment in there can steer it. That
  is also so when you ask to replace one, unless your words describe another program ("overwrite
  it with a program that ..."): without the old text, the writer would lose what you meant to keep.
- A plugin's result counts as text from outside unless the plugin says it isn't. A plugin that
  says so wrongly goes around the rule.
- Facts about you are shown to the model that picks tools. Versions before 1.2.2 could learn one
  from a file. `quietpost reset-memory` clears them.
- With a proxy in the system's settings, `web_fetch` can't check the address it
  reaches: the proxy looks the name up itself.
- The record of connections can't show name lookups (DNS), sockets that a library
  opens in C, UDP, or what other programs do, Ollama among them. Someone who can
  write the file can compute its hashes again.
- The default sandbox is best effort. On Windows nothing outside Python holds its process. On
  Linux and macOS the kernel refuses to open a file or a socket for it, and to start another
  process. What needs no open file, the kernel allows: making a folder or a link, changing
  rights, and renaming, emptying or deleting a file by its name. There only the audit hook
  refuses. The kernel doesn't limit how many processes root starts, nor on Linux a process with
  `CAP_SYS_ADMIN` or `CAP_SYS_RESOURCE`. So when the server runs as root, as it does in the
  Docker stacks, or with one of these capabilities, only the hook refuses those. And where the
  system doesn't let the process set the limits, as a seccomp profile can, the process goes on
  with the hook alone. Code that got past the guards on names could also ask whether a file
  exists and how large it is, and a bug in Python itself could undo the hook. Use
  `code_sandbox: container` for code you don't trust.
- With `code_sandbox: container`, the code and the texts it uses are part of the container's
  start command. Anyone who can use the Docker daemon can read them there while the container
  exists, and `DOCKER_HOST` can point to a daemon on another computer. The container is removed
  after each run. If that fails, a warning in the log names it (`sandbox_container_left`), but
  one that is left behind when Quietpost is stopped in the middle of a run isn't reported.
- `api_key` and `model_server_api_key` are kept as plain text in the config file
  or the environment.
- The image rule in the UI has no automated test.
