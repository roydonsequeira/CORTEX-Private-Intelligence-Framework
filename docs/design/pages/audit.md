# The Audit page

Built 23 Dec 2026 at `/audit`: `ui/src/components/audit/`. It shows what
[the audit](../audit.md) finds without a model, and follows
[the interface's design](../ui.md). This note holds what is particular to the page, and
the places where it departs from that design. Here this note wins.

## What it shows, in order

1. What was read: how many emails, their dates, when and from which file. The demo says
   that its emails are made up.
2. Four stamps: the people waiting, the organisations with your address, the newsletters
   you never open and the risky senders, each linked to its section. A stamp is printed
   when its section has finished; the others don't wait for it. When nothing in the mailbox
   says which emails were opened, the third stamp counts the mailing lists instead.
3. People waiting on you, each with the sentence that asks, and Dismiss. People you never
   wrote to come after, apart.
4. Who has your data: the organisations with a known breach first, then the others.
5. Newsletters you never open.
6. Senders that look risky, then the new addresses for names you know, apart.

Every row has a postmark that opens the email it came from.

Each section repeats the picture of its stamp and says what a mark in it stands for. The
pictures are drawn from the same lists as the rows, so a dismissed email loses its ray.

Subscriptions and bills, which the design's sketch shows, need the Reader and come with it.
Until then the page doesn't mention them.

## Rules for this page

- People are counted by address, and emails by row. One person can wait for two answers.
- An organisation is shown by its domain and never by its name in the email, which its
  sender chose. A breach is shown under the name the breach list gives it.
- A breach says that the organisation was breached. No sentence says or hints that you were
  in it. "Not confirmed" is shown when the list says so, and a breach from before the first
  email you have is marked.
- The source of the breach list is named and linked wherever its breaches are, as its
  licence (CC BY 4.0) asks. The demo's list is made up and says so.
- A sender that isn't listed isn't called safe.
- A dismissal takes effect at once and offers Undo. If saving it fails, the row comes back.
  Focus moves to the same button in the next row.
- Five rows are shown, and a button shows the rest. With six there is no button.

## Where it departs from the design

- Downloading the breach list has no dialog. The notice that offers it shows the one request
  that will be sent and to whom, and the button below it is the click that I8 asks for. A
  dialog would repeat the same sentence.
- There is no Unsubscribe button, because nothing can send that request yet. The section
  says to use the link in your mail app.
- Hidden text is outlined in red only in an email that fails a check. Newsletters hide a
  preview line in most issues, and a red warning on each would teach people to ignore it.
  There the outline is grey, and the line above the envelope says what a dashed outline
  means.
- A link whose text already shows the site it goes to gets no mark of its own.
- More than three images in a row are counted, not listed.
- A source opened from a link in the address bar appears without sliding, because nothing
  that loads by itself moves.

## The source sheet

`?source=<number>` opens it. It starts with what the email fails, in the order of
[the audit's reasons](../audit.md#senders-that-look-risky), and then links that go
somewhere other than they say. An email that fails nothing and passed DMARC says so, and
that passing tells who sent it and not whether they are honest.

When an email has a plain and a formatted version, the letter is the plain one. Links that
only the formatted version has are listed below it, one for each site.

A very long email shows its first 80 paragraphs, and a button shows the rest.

## States

| State | What the page shows |
|---|---|
| No mail read | `quietpost sync` with where to make Gmail's app password, then how to get the file from Google and the `quietpost import` command, then `quietpost demo`, each with a Copy button |
| An import is running | A bar with the emails read and the share of the file, updated every two seconds. The audit appears by itself when the import ends |
| An import that saved nothing for a minute | The same, and that the same command goes on from there |
| A section failed | The API's sentence and Try again; its stamp stays blank and says that it didn't finish, and no postmark is struck; the other sections stay |
| A section is still counted | Its stamp is blank and says what is being counted |
| Quietpost doesn't answer | What to check, and Try again |
| A section is empty | Why, in one sentence |
