# Threat model

This file says what Quietpost protects, against what, and which code and tests
enforce each guard. It covers 2.0.0a1, the release on PyPI from 15 Nov 2026: a
local agent with a chat UI, tools and memory. The `main` branch can also read a
mailbox file and keeps a record of its outbound connections, and the guards for
those are listed apart below. The rest of the inbox features aren't built yet. Their design, and the rules they must keep, are
in [docs/design/inbox.md](docs/design/inbox.md). A rule moves into this file
when the code and the test that enforce it are merged.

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
| Your prompts going to a model server on the internet | Loss of the device. [ADR-007](docs/architecture-decisions/ADR-007-encryption-at-rest.md) covers stored data. |
| A release changed between its build and PyPI | Denial of service through your own use of local resources |

## Guards in 2.0.0a1

Paths are under `src/quietpost/` unless they start with `ui/`, `tests/` or `.github/`.

| Guard | Code | Tests |
|---|---|---|
| The API listens on `127.0.0.1` and accepts only `localhost` and `127.0.0.1` as the Host name, which stops DNS rebinding from a web page. Browsers may call it only from local origins. Rate limits are on (200 requests a minute per client address, 60 for chat), an API key is optional, and the endpoint that runs a tool directly is off. | `config/settings.py`, `api/server.py`, `api/middleware/` | `tests/integration/test_api.py` |
| Tools reach only the workspace. A path must resolve inside the workspace folder, through any links; hidden files and folders are refused; a link swapped in after the check can't redirect the read or the write. Quietpost's own package and the plugins folder can't be written, and writes are limited to `allowed_write_extensions` (`.txt`, `.md`, `.json`, `.csv`, `.py` by default). | `tools/workspace.py`, `tools/builtin/filesystem.py` | `tests/unit/test_tools.py`, `tests/security/test_sr06_fs_toctou.py` |
| A file is written only when your own words ask to save one, and an existing file is replaced only when you ask for that. Text the agent reads never counts as you asking, and neither does text you quote, or paste after a request such as "summarize this". A paste with no quote marks and no such request can't be told apart from your own words. | `agent/executor.py`, `provenance.py` | `tests/unit/test_kernel.py`, `tests/security/test_sr03_instruction_text.py` |
| `web_fetch` opens only web addresses you wrote in the conversation; addresses from a file, a page or the model's guess are refused. The path and query must match what you wrote, and the host must match as written. It refuses loopback, private, link-local and reserved addresses, checks again at each redirect, and reads at most 2 MB. | `agent/executor.py`, `tools/builtin/web_fetch.py`, `network.py` | `tests/unit/test_kernel.py`, `tests/unit/test_tools.py` |
| Code the model writes runs under RestrictedPython in a separate process, with a time limit (10 seconds by default). Its `open()` reads the workspace and can't write. With `code_sandbox: container`, each run uses a Docker container with no network instead. The default sandbox is best effort; [SECURITY.md](SECURITY.md) says what that means. | `tools/sandbox.py`, `tools/builtin/code_exec.py` | `tests/unit/test_sandbox.py` |
| When the plan needs no tool (a direct answer, a refusal, writing code without running it), the model gets no tool schemas, so it has nothing to call. | `agent/kernel.py`, `agent/executor.py` | `tests/unit/test_kernel.py` |
| The model server must be on this machine or the local network. A public address is refused, and so are Ollama's cloud models: by name before any request, and by the `remote_host` Ollama reports for a model. | `models/endpoints.py`, `models/provider.py` | `tests/unit/test_model_endpoints.py`, `tests/unit/test_provider.py` |
| Answers can't load anything from another host. The UI shows images in an answer as links, and its Content-Security-Policy lets the page connect only to Quietpost's own server. | `ui/src/components/agent/Answer.tsx`, `api/web.py` | `tests/unit/test_web.py` (the policy). The image rule has no automated test. |
| Memory learns only from your own words, judged the same way as for file writes, so quoted material never becomes a fact about you. A run in which text from a file or page may have chosen a tool isn't learned as a habit. | `provenance.py`, `memory/semantic.py`, `agent/kernel.py` | `tests/security/test_sr03_instruction_text.py`, `test_sr04_semantic_memory.py`, `test_sr05_procedural_memory.py` |
| No telemetry. Trace and metric export is off by default (`telemetry_enabled: false`). | `config/settings.py`, `observability/` | `tests/unit/test_config.py` |
| Releases are built by a GitHub workflow from the tag and published through PyPI's trusted publishing, with an attestation for each file. | `.github/workflows/release.yml`, `scripts/check_dist.py` | `tests/unit/test_release_workflow.py` |

## Guards for imported mail

These are on `main` and not in 2.0.0a1.

| Guard | Code | Tests |
|---|---|---|
| Only Quietpost's own pages can use the routes under `/inbox`. A request that another web page caused is refused, by its `Origin` and `Sec-Fetch-Site` headers, also from another port of this computer, which CORS allows for the rest of the API. Browsers are told not to cache the answers. | `api/own_page.py`, `api/routes/inbox.py` | `tests/unit/test_inbox_api.py` |
| The agent can't read imported mail. It has no tool for it, `web_fetch` refuses addresses on this computer, and code in the sandbox has no network. The store lies outside the workspace unless you put it there. | `tools/builtin/`, `tools/sandbox.py` | `tests/unit/test_inbox_api.py`, `tests/unit/test_tools.py`, `tests/unit/test_sandbox.py` |
| Reading mail and the audit connect to nothing. One route does, on a click: it downloads the public breach list, with nothing from the mailbox in the request. | `audit/breaches.py`, `api/routes/inbox.py` | `tests/unit/test_audit_breaches.py`, `tests/unit/test_inbox_api.py`, and `tests/security/test_airplane_mode.py`, which reads and audits a mailbox with the network taken away |
| A hostile message can't stop an import or use unbounded memory: size, nesting, parts and kept text are limited, and the time to read its HTML grows with its length only. | `inbox/mime.py`, `inbox/mbox.py`, `inbox/html_text.py` | `tests/unit/test_inbox.py`, `tests/unit/test_inbox_properties.py`, `tests/unit/test_html_text.py` |
| An email is shown as text, set apart from Quietpost's own words. Nothing in it loads or opens. A link shows the site it really goes to, a link that names another site is flagged, and text that the email's own markup hides is outlined. | `inbox/html_text.py`, `inbox/letter.py`, `ui/src/components/Envelope.tsx`, `api/web.py` | `tests/unit/test_html_text.py`, `tests/unit/test_inbox_api.py`, `tests/unit/test_web.py`; the page itself was checked by hand in a browser |
| An email shown in the terminal (`quietpost check-audit`) can't act on it: control characters, direction marks and invisible characters are removed. It is shown on the terminal's separate screen, which keeps nothing to scroll back to, and never when the output goes to a file or another program. The result file holds counts and no text from an email. | `terminal.py`, `check_cli.py`, `audit/check.py` | `tests/unit/test_terminal.py`, `tests/unit/test_check_audit.py` |
| Mail that is deleted leaves the store's files. `quietpost delete-mail` deletes the store and the files SQLite keeps beside it, and refuses while an import has it open. When a new file replaces an earlier one, the store is rewritten first, because SQLite leaves deleted rows readable in its file. When an email is gone from the mail server, a sync overwrites it and drops its words from the search index. | `inbox/store.py`, `mail_cli.py` | `tests/unit/test_inbox.py`, `tests/unit/test_mail_cli.py`, `tests/unit/test_sync.py` |
| The import opens the mailbox file for reading only. | `inbox/mbox.py` | `tests/unit/test_inbox.py`, `tests/unit/test_mail_cli.py` |
| `quietpost sync` can't change the mailbox on the server. Its client has seven commands, all for reading, opens folders with `EXAMINE` and asks for contents with `BODY.PEEK`, so nothing is even marked as read. A folder's name can't carry a command of its own. | `inbox/imap.py` | `tests/unit/test_imap.py`, `tests/unit/test_sync.py`; `tests/integration/test_greenmail.py` records what is sent to a mail server from another project and compares every folder and flag |
| The mail password is sent only over an encrypted connection to a server whose certificate fits its name, or to this computer. It is kept in the operating system's keyring, never in a file of Quietpost's, a log or an error message. `quietpost delete-mail` deletes it. | `inbox/imap.py`, `inbox/password.py`, `sync_cli.py` | `tests/unit/test_imap.py`, `tests/unit/test_sync_cli.py` |
| A sender can't choose an email's labels or thread, which decide whose mail it is. In a synced mailbox they come from the server's answers. In an `.mbox` file, Google's headers count only above the lines that mail servers add. | `inbox/sync.py`, `inbox/mime.py` | `tests/unit/test_sync.py`, `tests/unit/test_inbox.py` |

## Guards on outbound connections

These are on `main` and not in 2.0.0a1. [The design note](docs/design/inbox.md#the-record-of-connections)
has the details and the limits.

| Guard | Code | Tests |
|---|---|---|
| Quietpost's own clients connect only where each may: the model server in the settings, while its host is on this computer or the local network; the mail server that you name to `quietpost sync`; public addresses for `web_fetch`; haveibeenpwned.com for the breach list; example.com for `quietpost doctor --online`. The host is looked up once, every address is checked, and the connection goes to an address that was checked, so a DNS server that answers differently later can't change where it goes. If the HTTP library changes so that this can't be enforced, no client is made. | `trust/guard.py`, `network.py` | `tests/unit/test_trust_guard.py`, `tests/security/test_network_gate.py` |
| Each connection to another computer is recorded before it is made. If it can't be recorded, it isn't made. Refusals are recorded too. The entries are chained by hashes, so one that was changed or removed later shows on the Trust page. | `trust/ledger.py`, `api/routes/connections.py` | `tests/unit/test_trust_ledger.py`, `tests/unit/test_connections_api.py` |
| While the server runs, TCP connections that don't come from these clients, such as a plugin's, are recorded as well. They aren't stopped. | `trust/watch.py` | `tests/unit/test_trust_watch.py` |
| Only Quietpost's own pages can read the record, by the same check as for imported mail. | `api/own_page.py` | `tests/unit/test_connections_api.py` |

## Known gaps

- An email can hide text in ways the import doesn't recognise: with a style sheet, or by
  its colour or its size. That text is kept and shown like the rest, without an outline.
  When an email has a plain and a formatted version, only the plain one's text is kept.
- A program that runs as you can read the mail password from the operating system's
  keyring. On Windows and Linux an unlocked keyring doesn't tell programs apart.
- On a mail server that adds no `Authentication-Results` header, an email that a filter
  moves out of the inbox and that has your address in From counts as yours.
- `quietpost sync` was tested against a mail server from another project and one written
  for the tests, not yet against Gmail itself.
- Imported mail is stored as plain text, and Quietpost relies on full-disk encryption
  ([ADR-007](docs/architecture-decisions/ADR-007-encryption-at-rest.md)). On `main`,
  `quietpost doctor` and `quietpost import` say when the system doesn't confirm that the
  drive is encrypted, but nothing stops you from storing mail there. The check can't see
  every kind of encryption, and its answers on an encrypted Windows drive and on macOS were
  tested with made-up replies only ([details](docs/design/inbox.md#encryption-at-rest)).
- Deleting the store doesn't overwrite it. Its contents can stay on the drive until the
  space is used again, and in backups.
- Any program on this computer that can call the API can read imported mail,
  unless `api_key` is set.
- The chat agent can read a file or a page and then call tools in the same run.
  The guards above limit what those calls can do, but nothing stops the model
  from trying what the text says. The inbox features use a different design for
  this reason ([ADR-006](docs/architecture-decisions/ADR-006-no-tools-while-reading-mail.md)).
- In 2.0.0a1, `web_fetch` resolves a host name to check it, and the HTTP client
  resolves it again to connect. A DNS server that answers differently the second
  time could point the fetch at a private address
  ([#41](https://github.com/roydonsequeira/CORTEX-Private-Intelligence-Framework/issues/41)).
  `main` connects to the address it checked. With a proxy in the system's settings
  the gap remains there too: the proxy looks the name up itself.
- The record of connections can't show name lookups (DNS), sockets that a library
  opens in C, UDP, or what other programs do, Ollama among them. Someone who can
  write the file can compute its hashes again.
- The default sandbox runs RestrictedPython, which is best effort. Use
  `code_sandbox: container` for code you don't trust.
- 2.0.0a1 doesn't switch off Chroma's own telemetry setting. In Chroma 1.5.9,
  the version this was checked against, its telemetry client does nothing, so
  nothing is sent, but that depends on Chroma's version. `main` switches it off
  in code.
- `api_key` and `model_server_api_key` are kept as plain text in the config file
  or the environment.
- The image rule in the UI has no automated test.
