# Security Policy

## Supported versions

Security fixes ship in the newest release, and the alphas of 2.0 are releases too. There are
none for CORTEX 1.x. Please reproduce on the most recent tag (or `main`) before reporting an
issue.

| Version | Supported |
|---|---|
| newest release, alphas included | yes |
| anything older, and 1.x | no |

## Reporting a vulnerability

**Do not open a public issue for security problems.**

Report privately through GitHub's **"Report a vulnerability"** button under the
repository's **Security** tab (Private Vulnerability Reporting). If that is
unavailable, contact the maintainer through their GitHub profile and request a
private channel before sharing details.

Please include:

- a description of the issue and its impact,
- the version or commit you tested,
- reproduction steps or a proof of concept,
- any suggested remediation.

We aim to acknowledge a report within 72 hours and to agree on a disclosure
timeline once the issue is confirmed. Please give us a reasonable window to ship
a fix before any public disclosure.

## Threat model and scope

Quietpost is designed to run on hardware you control. Its guardrails chiefly
contain code the LLM generates from a malicious or injected prompt. By default
the API is reachable only from the local machine: it binds to `127.0.0.1`,
accepts browser requests only from the local UI's origin, rejects unknown
`Host` names (DNS rebinding), and keeps the direct tool-execution endpoint
disabled. Exposing it beyond loopback without `api_key` is unsupported. See the
**Security Model** section of the [README](README.md) for what each guardrail
does and does not guarantee, and [THREAT_MODEL.md](THREAT_MODEL.md) for the code
and tests behind each one and the known gaps.

In scope:

- sandbox escapes from `python_exec` (see *Code execution* in the README),
- filesystem-guard bypasses (workspace-root escape through the filesystem tool,
  `doc_search` or `python_exec`'s read-only `open()`, writes through `open()`,
  extension bypass, reading hidden files such as `.env`, writing into Quietpost's
  own code or plugins folder),
- ways for text the agent reads (a file, a document, a web page) to make it send
  data off the machine, for example through a fetched URL or an image in an answer,
- authentication/authorization bypasses when `api_key` is configured,
- request handling that lets one client affect another,
- ways for a web page or another origin to reach a default (loopback) instance,
- ways to make `quietpost sync` change a mailbox, or send the mail password anywhere
  but to a server whose certificate fits its name,
- ways for an email to load something from another host, to act on the page or the
  terminal that shows it, or to be read by another web page or by the agent's tools,
- connections to another computer that the record on the Trust page leaves out, apart
  from the ones that [THREAT_MODEL.md](THREAT_MODEL.md) names.

Out of scope:

- attacks that assume untrusted code is safe to run in the best-effort `restricted`
  sandbox: set `code_sandbox: container` for code you don't trust,
- denial of service from unbounded local resource use on your own machine,
- issues in third-party models or Ollama itself (report those upstream).
