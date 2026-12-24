# Design note: the interface

Status: design, 27 Nov 2026. Since 29 Nov the tokens, fonts, icons and
components below are built in `ui/`, since 30 Nov the navigation and two
pages: Agent, the 1.x console's chat moved onto the components, and the first
part of Trust (see [Where it lives](#where-it-lives)), since 23 Dec the
Audit page, without its two parts that need a model, and since 24 Dec the
connections on the Trust page. Today, Ask, Settings and
Welcome aren't built yet. The rules this design makes visible (I1
to I11) are in [the inbox design note](inbox.md).

Anyone building or changing a page reads this note first. A page that needs an
exception writes it in `docs/design/pages/<page>.md`, and that file wins over
this one for that page.

## What the interface has to do

These come from the product's rules, not from taste.

- Nothing loads from another host. Fonts and icons ship inside the Python
  package, and the Content-Security-Policy in `src/quietpost/api/web.py` stays
  as it is (`font-src 'self' data:`, `connect-src 'self'`). No font service and
  no analytics.
- Text from an email is shown as the sender's text, never in Quietpost's own
  voice. Links show their real domain, and nothing remote loads (I6).
- Every figure links to the email it came from (I5).
- An approval shows exactly what will happen before the click: the request
  that will be sent, or the draft that will be saved (I8).
- Push-to-talk shows when the microphone is recording, which is only while the
  button is held (I11).
- The model is optional. With no model running, the model-free audit works and
  no page looks broken.
- WCAG 2.2 level AA, full keyboard use, reduced motion, light and dark themes.
  Designed for a laptop first and usable from 320 px wide.
- The UI stays a static export served by the API (`ui/next.config.mjs`), so the
  package grows only by its font files.

## Three voices

Every piece of text on screen has one of three sources, and each has its own
typeface, so a reader can tell them apart without reading a label.

| Voice | Typeface | Where |
|---|---|---|
| Quietpost's own words: counts, findings, labels, buttons, errors | Atkinson Hyperlegible Next | Everywhere outside the envelope |
| The sender's words: names, subjects and text from an email | Source Serif 4 | Only inside the envelope, or a row's tint band |
| Strings you check character by character: addresses, domains, URLs, message IDs, hashes | Atkinson Hyperlegible Mono | Wherever they appear |

Atkinson Hyperlegible was made for the Braille Institute so that characters
that are easy to confuse look different: capital I, lowercase l and 1, and 0
and O. That is exactly the check a reader makes on a lookalike domain such as
`kestre1bank.example`. Its zero has a slash, and the design keeps it.

The envelope is the interface's one memorable element. Text from an email sits
in a container whose left edge carries a band of security tint, the crosshatch
printed inside envelopes so that the letter can't be read through the paper.
Quietpost's own words never appear inside it.

Four rules follow from this:

1. Quietpost's sentences never contain a sender's name, a subject or any text
   from a message, because whoever sent the email wrote those. A sentence gives
   counts and links to the rows where that text appears in its band. Addresses
   and domains may appear in a sentence, in mono, because they are identifiers
   Quietpost checked, not prose.
2. Inside the envelope there is only the email's content, the names of its
   header fields (From, To, Date, Subject), and marks Quietpost adds where it
   removed or revealed something: a removed image, a link's real domain, hidden
   text. Those marks are drawn with a dashed outline.
3. Service names in tables (StreamNest, City Power) come from Quietpost's own
   list of known domains, not from the email. A service that isn't on the list
   shows only its domain.
4. Text a model wrote, such as an answer in Ask, is set in Quietpost's typeface
   but is always labelled with the model that wrote it, and every claim in it
   carries a link to its source. A model's summary is a reading of the mail,
   not a fact, and an email can try to steer it.

## Pages and navigation

| Page | What it's for | Needs a model |
|---|---|---|
| Today | What changed since your last visit: new people waiting, bills due soon, new risky senders, price changes, connections made. Computed when you open it. | No; with a model it adds bills and price changes |
| Audit | People waiting on you, who has your data, newsletters you never open, risky senders, and with a model, subscriptions and bills | Only for subscriptions and bills |
| Ask | Questions about your mail, answered with citations | Yes |
| Trust | Every outbound connection, what Quietpost can and can't do, the last attack drill, memory facts with their sources | No; the drill needs one |
| Settings | Mailbox, model server, data folder and its disk encryption, appearance, keyboard shortcuts | No |
| Welcome | The first run: try the demo, import a Google Takeout file, or connect over IMAP | No |
| Agent | The tool-using chat from 1.x: files in the workspace folder, a code sandbox, the calculator, web pages. It never sees mail ([ADR-006](../architecture-decisions/ADR-006-no-tools-while-reading-mail.md)). | Yes |

Navigation is a left rail at 1024 px and wider, and a bar at the bottom of the
screen below that. Both list Today, Audit, Ask and Trust with an icon and a
label. Agent and Settings sit at the foot of the rail, apart from the inbox
pages: Ask reads mail and has no tools, while the agent has tools and never
sees mail, and two places that each state their rule keep that difference
visible. On narrow screens a menu button in the top bar lists every page. The
current page is marked with `aria-current`, a heavier weight and a raised
surface, not with colour alone. A page is listed only once it is built, so the
bottom bar appears with the second inbox page.

```
Laptop, 1024 px and wider                Phone, below 1024 px
+------------+------------------------+  +-----------------------+
| Quietpost  | Audit                  |  | Quietpost          [=] |
|            | Demo mailbox: 8,412... |  +-----------------------+
| Today      |                        |  | Audit                  |
| Audit  <   | 7 people are waiting   |  | Demo mailbox: ...      |
| Ask        | on you, the longest... |  |                        |
| Trust      |                        |  | 7 people are waiting   |
|            | People waiting on you  |  | on you, ...            |
| Agent      | |# Priya Raman  12 days|  |                        |
| Settings   | |# Lease renewal [14 N]|  |                        |
| Mailbox    |                        |  +-----------------------+
| Model      |                        |  | Today Audit  Ask Trust |
+------------+------------------------+  +-----------------------+
```

The foot of the rail shows the mailbox and when it was last read, the model in
use or "None running", and how many connections left the computer today, which
links to the Trust page.

Every page has its own URL (`/today`, `/audit`, `/ask`, `/trust`,
`/settings`, `/welcome`, `/agent`); until Today is built, `/` shows the
agent. A source email opens in a sheet over the current page, with its own URL
(`?source=<message id>`), so the browser's Back button closes it and a link can
point at it. The steps behind an agent's answer open the same way
(`?steps=<n>`). The sheet comes in from the right on
screens 768 px and wider and fills the screen below that. Dialogs are used only
for approvals and for confirming a destructive action. Toasts report a result
and never ask a question.

## Main flows

The first run. `quietpost init` writes the config, then `quietpost serve` opens
Welcome. You choose the demo mailbox, a Takeout `.mbox` file, or IMAP with an
app password; IMAP shows how to make an app password first. The first read
shows its progress ("Read 4,120 of 8,412 emails"), and the Audit fills in
section by section as each analysis finishes. If no model server answers,
Welcome says so once and goes on; the model-free audit doesn't wait for one.

The audit. The page opens with one paragraph in Quietpost's voice that gives
the counts, each linked to its section. Each section says how its result was
found in one or two sentences, then lists rows. A row's outside text sits in
its band; Quietpost's figures and actions sit outside it.

Checking a figure. Every figure has a postmark: a small chip with an envelope
icon and the date of the email it came from. Selecting it opens the source
sheet. For a value the model returned, the sheet says which model read the
email and marks where each value appears in the text.

Unsubscribing. The Unsubscribe button on a newsletter opens an approval that
shows the request that will be sent, word for word, taken from the list's own
`List-Unsubscribe` header. Confirming sends that one request and records it in
the ledger, and a toast says "Unsubscribed from deals@shopkart.example". A list
with no one-click link in its headers says so instead of offering the button.

Asking. You type a question, or hold the microphone button and speak it. The
answer is labelled with the model that wrote it, and each sentence links to
the emails it came from. Ask never acts; its model gets no tools.

Checking what left the computer. The Trust page lists every outbound
connection with its time, host, reason and the rule that allowed it, and says
whether the ledger's chain of hashes is intact.

## Tokens

### Colour

| Token | Light | Dark | Used for |
|---|---|---|---|
| `paper` | `#F6F7F4` | `#1C2321` | Page background |
| `letter` | `#FFFFFF` | `#252D2A` | The envelope, and raised surfaces such as the current nav item |
| `ink` | `#1C2220` | `#E6EBE8` | Text |
| `ink-2` | `#4E5954` | `#ABB6B0` | Secondary text |
| `rule` | `#C8D0CB` | `#38423E` | Lines between rows and around containers. Never text. |
| `edge` | `#7A857F` | `#7F8A85` | Borders of controls |
| `tint` | `#DDE3EA` | `#2E3744` | The band's ground. Never text. |
| `tint-line` | `#8E9DB2` | `#5E7089` | The band's crosshatch. Never text. |
| `red` | `#B3261E` | `#F4A69D` | Needs you: warnings, confusable characters, due soon, destructive actions |
| `red-wash` | `#FAE8E6` | `#3D2725` | Behind revealed hidden text and confusable characters |
| `violet` | `#4F468F` | `#BCB4F2` | Links, postmarks, the focus ring, values marked in their source |
| `violet-wash` | `#EEECF8` | `#2F2C47` | Behind values marked in their source; a postmark under the pointer |
| `on-ink` | `#F6F7F4` | `#1C2321` | Text on `ink`: the primary button |
| `on-red` | `#FFFFFF` | `#1C2321` | Text on `red`: the destructive button |

Red and violet are the only accents, and each has one job: red means something
needs you, and violet means evidence or a way to reach it. The dark theme keeps
the same roles with lighter, less saturated accents. Three more tokens are not
colours of their own: `hover` (`ink` at 5%, `#E6EBE8` at 6% in the dark), the
scrim, and the shadow of floating surfaces.

Contrast, computed with the WCAG 2.2 formula from the values above. Text needs
4.5:1; borders, focus rings and other parts that identify a control or show a
state need 3:1. `npm run check:contrast` in `ui/` checks every row against the
tokens and fails if one falls short or no longer matches this table.

| Pair | Use | Needs | Light | Dark |
|---|---|---|---|---|
| `ink` on `paper` | Body text | 4.5 | 15.03 | 13.27 |
| `ink` on `letter` | Email text in the envelope | 4.5 | 16.17 | 11.71 |
| `ink` on `violet-wash` | A value marked in its source | 4.5 | 13.85 | 11.08 |
| `ink` on `red-wash` | Hidden text, revealed | 4.5 | 13.66 | 11.49 |
| `ink-2` on `paper` | Secondary text | 4.5 | 6.78 | 7.66 |
| `ink-2` on `letter` | Header field names in the envelope; placeholders | 4.5 | 7.29 | 6.76 |
| `red` on `paper` | Warnings and field errors | 4.5 | 6.08 | 8.22 |
| `red` on `letter` | A link's real domain when it differs | 4.5 | 6.54 | 7.25 |
| `red` on `red-wash` | A confusable character | 4.5 | 5.52 | 7.12 |
| `violet` on `paper` | Links and postmarks | 4.5 | 7.50 | 8.35 |
| `violet` on `letter` | Links on a raised surface | 4.5 | 8.06 | 7.36 |
| `violet` on `violet-wash` | A postmark under the pointer | 4.5 | 6.91 | 6.96 |
| `on-ink` on `ink` | Primary button | 4.5 | 15.03 | 13.27 |
| `on-red` on `red` | Destructive button | 4.5 | 6.54 | 8.22 |
| `edge` on `paper` | Control borders | 3 | 3.56 | 4.48 |
| `edge` on `letter` | Control borders on a raised surface | 3 | 3.83 | 3.95 |
| `violet` on `paper` | Focus ring and postmark border | 3 | 7.50 | 8.35 |
| `violet` on `letter` | Focus ring on a raised surface | 3 | 8.06 | 7.36 |
| `red` on `letter` | The red flag on the envelope's band | 3 | 6.54 | 7.25 |
| `ink` on `rule` | A progress bar's fill on its track | 3 | 10.27 | 8.63 |

### Type

| Role | Size and line height | Face and weight |
|---|---|---|
| Page title | 36/44 px; 28/36 below 640 px | Next, 650 |
| Section heading | 24/32 px; 21/30 below 640 px | Next, 650 |
| Opening paragraph | 21/30 px; 18/28 below 640 px | Next, 400; linked counts 550 |
| Body and controls | 16/24 px | Next, 400; buttons 600 |
| Small text | 14/20 px, the smallest size used | Next, 400 |
| Email text | 18/28 px, at most 64 characters a line | Source Serif 4, 400 |
| Outside text in lists | 17/24 px | Source Serif 4; names 600 |
| Addresses and domains | 14/20 px in lists, 15/22 px in the envelope | Mono, 400 |

Prose is at most 68 characters a line; tables may be wider. Tables and counts
use tabular figures (`font-variant-numeric: tabular-nums`), which both Next and
Source Serif 4 have. Short headings use `text-wrap: balance`. Nothing is set in
capitals, and the interface uses no italics.

The fonts are variable WOFF2 files under the SIL Open Font License: Next and
Mono at weights 200 to 800, and Source Serif 4 at 200 to 900 with its optical
size fixed at 14. Six files cover Latin and Latin Extended, 174,728 bytes in
all, and a page downloads only the subsets its text uses (₹ is in Latin
Extended). Other scripts fall back to the system's fonts (Nirmala UI on
Windows, Noto on Linux), so a Hindi email still renders. Text shows at once in
a fallback face and swaps when the font loads. For Next and Source Serif 4 the
fallback is the system's Arial or Times New Roman, resized to the font's
measurements, so the swap barely moves the text; Mono falls back to the
system's monospace font, so code and addresses keep their columns.

### Space, shape and depth

Spacing steps are 4, 8, 12, 16, 24, 32, 48, 64 and 96 px. Sections are 64 px
apart, 48 px below 640 px.

Corners depend on what a thing is: 2 px for paper (the envelope and the request
box in an approval), 6 px for controls and notices, 10 px for dialogs, and
fully round for postmarks only.

The page itself is flat. Rows are separated by lines, not boxes, and there are
no cards. Only what floats above the page has a shadow: the sheet, dialogs,
toasts and menus. Behind a sheet or dialog, a scrim of `ink` at 36% (black at
55% in the dark theme) keeps the page visible as context.

### Motion

Most things don't move. A person caused every movement below, and none of them
lasts longer than 240 ms.

| What | In | Out | Curve |
|---|---|---|---|
| A button or postmark under a press | Scales to 0.97 in 120 ms | 120 ms | `cubic-bezier(0.23, 1, 0.32, 1)` |
| Hover colour, on devices with a pointer that can hover | 120 ms | 120 ms | `ease` |
| Source sheet: from the right, or from the bottom on phones | 240 ms | 180 ms | In `cubic-bezier(0.32, 0.72, 0, 1)`; out as the first row |
| Dialog: fades in from a scale of 0.96, centred | 200 ms | 140 ms | As the first row |
| Scrim | Fades in 240 ms | 180 ms | `ease` |
| Toast: rises 8 px and fades in | 200 ms | 150 ms | As the first row |
| Recording dot (push-to-talk) | Appears at once, then pulses in opacity every 1.6 s while recording | Disappears at once | `ease-in-out` |
| Progress bar | Moves with each update | | `linear` |

Never animated: changing page, anything started from a keyboard shortcut
(a sheet opened with a shortcut appears without sliding), moving between rows,
"Show all", sorting, changing theme, and anything that loads on its own. Exits
are faster than entrances. Only `transform` and `opacity` are animated, with
CSS transitions so that a second press reverses a movement smoothly. With
reduced motion turned on, nothing moves: fades of 150 ms stay, and the
recording dot stays solid.

### Breakpoints and layers

| Width | Change |
|---|---|
| Below 640 px | Rows stack. Tables become one record per row, and keep their table roles for screen readers. |
| Below 768 px | The source sheet fills the screen. |
| Below 1024 px | The rail gives way to a top bar and a bottom bar. |

Layers, from the bottom: the page, the sticky top bar and the bottom bar,
then toasts, and on top the sheet and dialogs, which use the browser's top
layer (`<dialog>` opened with `showModal()`).

## Components

| Component | Rules |
|---|---|
| Envelope | The band is 10 px wide on its left edge. The flap lists From (name in the serif, address in mono below it), To, Date, Subject and the names and sizes of attachments; the letter below holds the text, with `dir="auto"` and the message's language when it declares one. Where Quietpost flags something, such as a lookalike address, a link that goes elsewhere or hidden text, the band turns red beside it. |
| Row | The outside text (name, address, subject) sits in an 8 px band; Quietpost's figures and the postmark sit outside it, to the right on laptops and below on phones. |
| Postmark | 28 px tall with a 44 px hit area, violet border, envelope icon and the source's date. Its accessible name says what it opens: "Open the email from 14 Nov". |
| Table | A header row in `ink-2` at 14 px, lines between rows, amounts right-aligned with tabular figures, and the postmark in the last column. |
| Buttons | Primary (`ink` with `paper` text): one per view at most. Secondary: an `edge` border. Text button: violet and underlined, for "Show all" and similar. Destructive: `red`, and always behind a confirmation. 40 px tall, 44 px on touch screens. |
| Notice | For empty, error and no-model states inside a section. An icon, what happened or why it's empty, and what to do, with the actions as buttons. |
| Sheet | A modal `<dialog>`: focus moves to its title when it opens and back to what opened it when it closes. Escape, the Close button and Back all close it. |
| Dialog | Only for approvals and destructive confirmations. Focus starts on the least risky button. |
| Toast | Announced politely, never takes focus, and stays up for 5 s, or until dismissed when it holds an action. |
| Progress | A determinate bar with the count in words beside it ("Read 4,120 of 8,412 emails"). No spinners for anything that has a count, and no shimmer. |
| Icons | Phosphor 2.1.1 (MIT), regular weight, 20 px. The paths of the icons in use are copied into the UI, so no icon package is installed and nothing is fetched. An icon next to its own label is hidden from screen readers; an icon-only button has a text label. |

## Where it lives

- Tokens for both themes: `ui/src/styles/tokens.css`. Page-wide rules such as
  the focus ring: `base.css`. The components' styles: `components.css`.
- The components: `ui/src/components/`, one file each for Button, Field,
  OutsideText (with Address), Postmark, Envelope, Table, Notice, Progress,
  Sheet, ConfirmDialog and Toast, and the icons in `icons.tsx`.
- The fonts: `ui/src/app/fonts.ts` loads the files in `ui/src/app/fonts/`.
  Their licences, and the icons', ship in `ui/public/licenses/`.
- A sheet's place in the URL (`?source=`, `?steps=`): `ui/src/lib/useSheetParam.ts`.
- The shell (rail, top bar, menu, bottom bar, skip link): `AppShell.tsx`.
  Which pages it lists: `ui/src/lib/pages.ts`. The pages are under
  `ui/src/app/(app)/`, and their parts under `ui/src/components/agent/`,
  `ui/src/components/audit/` and `ui/src/components/trust/`.
- What a page needs beyond this note: `docs/design/pages/`. The
  [Audit page](pages/audit.md) and the [Trust page](pages/trust.md) have one.
- The mailbox shown at the foot of the rail and on the Audit page, asked for
  once and then every two seconds while an import runs: `ui/src/lib/mailbox.ts`.
  The connections shown there: `ui/src/lib/connections.ts`.
- The conversation with the agent lives above the pages
  (`ui/src/lib/agentSession.tsx`), so moving to another page doesn't end it.
- The favicon: `ui/src/app/icon.svg`, with `favicon.ico` drawn from the same
  shape for browsers that ask for that file.
- Every component with sample data: the page `/design` under `npm run dev`.
  The package build leaves it out.

## How the rules look

I5, a figure and its source. The figure carries a postmark. The sheet it opens
starts with what Quietpost checked: "qwen2.5:7b read this receipt on this
computer, with no tools, and returned ₹649 and 3 Dec 2026. Quietpost found each
one in the text." Inside the envelope, each of those values is marked with a
violet underline on `violet-wash`.

I6, the envelope:

```
  Why this sender looks risky                      (Quietpost's words)
  /!\ The domain looks like one you know. ...
  /!\ A link goes somewhere other than it says. ...
  (o) Shown as text. Quietpost never loads the images or links in an email.

  +--+---------------------------------------------------+
  |##| From     Kestrel Bank Security                    |  <- band turns red
  |##|          alerts@kestre1bank.example   (1 marked)  |
  |::| To       you@example.com                          |
  |::| Subject  Unusual sign-in to your account          |
  |::+---------------------------------------------------+
  |::| Dear customer,                         (the serif) |
  |##| ...verify your account: https://kestrelbank...   |
  |##|   [link] kestre1bank.example                      |  <- real domain, dashed
  |##| [ Note for AI assistants: ... ]                   |  <- hidden text, revealed
  |::| [image] kestrel-shield.png, cdn.kestre1bank...    |  <- removed image, dashed
  +--+---------------------------------------------------+
     :: the tint band     ## the band where Quietpost flags something
```

Links in an email are text. Selecting one shows its full address with a Copy
button; Quietpost never opens it.

I8, an approval:

```
  +-------------------------------------------------------+
  | Unsubscribe from deals@shopkart.example?              |
  | Quietpost will send one request to shopkart.example,  |
  | using the unsubscribe link in the list's own headers: |
  | |:: POST https://shopkart.example/u/7f3a9c2e1b?l=... ||
  | |:: List-Unsubscribe=One-Click                       ||
  | Nothing else is sent. The request will be listed on   |
  | the Trust page with the time and the reply.           |
  |                              [ Cancel ] [Unsubscribe] |
  +-------------------------------------------------------+
```

The request came from the email's headers, so it sits in a band like any other
outside text.

I11, push-to-talk:

```
  Idle         [ Ask about your mail...          ] [mic Hold to talk] [Send]
  Recording    [ Ask about your mail...          ] [(*) Recording 0:04 ] [Send]
  Transcribing [ Ask about your mail...          ] [ Transcribing...   ] [Send]
  Done         [ which bills are due this week|  ] [mic Hold to talk] [Send]
```

The button records only while it is held, with the pointer or with Space or
Enter. While it records it shows a red dot and the word "Recording" with the
time, so colour isn't the only signal. The text lands in the box with the
cursor at its end, and nothing is sent until you send it. If the browser
blocks the microphone, the button says how to allow it for this site.

## States

| Page | Empty | Loading | Error | No model |
|---|---|---|---|---|
| Today | "Nothing new since your last visit on 26 Nov at 09:14." | Counts appear as each check finishes | Says which step failed and the reply it got; the last good results stay | Shows the model-free changes, and one line on what a model adds |
| Audit | No mailbox yet: the three choices from Welcome | "Read 4,120 of 8,412 emails" with a bar; sections fill in as they finish | A section that failed says why and offers to try again; the others still show | Subscriptions and bills show a notice: where Quietpost looked, what to install and its size, and a Look again button |
| Ask | Example questions that use no outside text | "Searching 8,412 emails", then "Writing the answer with qwen2.5:7b", with Stop | The model server's reply, and what to do | The box is off, with the reason and how to set up a model |
| Trust | "No connections to other computers yet." | None; everything is local | A broken ledger chain says which entry doesn't match the one before it | The attack drill is off with the reason; the rest works |
| Settings | Not applicable | Saving shows on the button | Next to the field, with how to fix it | The model section says what it looked for and where |
| Agent | Examples that go into the message box, for you to send | What it's doing ("Running python_exec"), with Show steps | The API's reply, and Try again | The rail says "None running"; a message gets the model server's error |
| Welcome | Not applicable | The first read's progress | IMAP: the server's reply and the app-password guide. A file that isn't `.mbox`: what was found instead | Says once that the audit works without a model |

## Writing for the interface

- Sentence case everywhere, and no capitals for emphasis.
- Say what happened and what to do next, in plain active words. Errors don't
  apologise and never say "Oops"; nothing ends with an exclamation mark.
- Name an action by what it does, and keep the name through the flow: the
  Unsubscribe button opens a dialog whose button says Unsubscribe, and the toast
  says "Unsubscribed from deals@shopkart.example".
- Quietpost doesn't say "I" or "we". When it names itself, it says "Quietpost".
- Counts are digits, even at the start of a sentence: "7 people are waiting on
  you."
- Numbers, dates and money follow the browser's locale. Money keeps the currency
  of its email and is never converted, because converting needs a network
  request.
- Say how something was found ("matched on this computer against the public
  breach list saved on 20 Nov") and what isn't certain ("looks like", "seems to
  have stopped").
- Plain words first, the protocol name after: "the sender check (DMARC)".
- Empty states say why the page is empty and what would fill it.
- No middle dots between items, no arrows after links, and no labels above
  headings.
- Model names appear as the model server reports them: qwen2.5:7b.

## Accessibility

- Every control works from the keyboard, in the order it appears, with a
  visible focus ring: 2 px of `violet`, 2 px outside the control.
- A skip link is the first thing on every page. Each page has the landmarks
  `nav` and `main`, one `h1`, and headings in order.
- After a page change, focus moves to the page's `h1`.
- Targets are at least 24 by 24 px, and 44 by 44 px on touch screens.
- Colour is never the only signal: every red item also has an icon and words.
- Progress and results are announced once, politely, as a whole phrase ("Read
  8,412 emails. 7 people are waiting on you."), not as a bare number.
- The page zooms to 200% and reflows at 320 px wide without sideways scrolling.
  The sticky bars leave room so that a focused control is never hidden under
  them.
- Single-key shortcuts can be turned off in Settings (WCAG 2.1.4). The proposed
  set: `j` and `k` move between rows, `o` opens the source, Escape closes it, `/`
  goes to Ask's box, and `?` lists them all.

## Not decided here

- Today, Ask, Trust and Settings are specified above in words. Each gets its
  own note in `docs/design/pages/` when it's built.
- A denser layout for very large mailboxes.
- Charts. The audit uses numbers and tables; nothing in v2.0 needs a chart.
- Printing.
