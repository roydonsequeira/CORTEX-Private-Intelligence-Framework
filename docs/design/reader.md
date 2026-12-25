# Design note: the Reader

Status: built, 25 Dec 2026, in `src/quietpost/reader/`. Nothing calls it yet. The lists of
subscriptions and bills will be its first use.

The Reader turns one email into a few facts about money: what kind of email it is, who gets
the money, and what each sum and date in it stands for. It uses a model on this computer.
Anyone can write an email, so the Reader is built on two rules from
[the inbox design](inbox.md#the-rules):

- I1: the model gets no tools while it reads an email. An email can ask for anything, and
  there is nothing to call.
- I5: every figure comes from the email. The model can't write one.

## How an email is read

1. `reader/view.py` makes the text that the email's owner sees. Text that the email hides is
   left out, and so are characters that show nothing, text that is displayed backwards
   (Unicode overrides), and everything in a web address after its site. Each character keeps
   its place in the stored text.
2. `reader/values.py` finds the sums and dates in that text with plain code, and works out
   their values.
3. `reader/reader.py` sends the model the text and a numbered list of those sums and dates.
   The answer has to fit a JSON schema that is made for this email: for each number the model
   picks what it is from a fixed list, such as `due`, `paid` or `new_price`.
4. `reader/grounding.py` checks the answer and builds the `Reading`. Each value in it has its
   place in the stored email, so a page can show the source beside the figure.

The model is sent this, after its instructions:

```
| From: Tamarind Bank <cards@tamarindbank.example>
| Subject: Your Tamarind Bank credit card statement for November 2025
| Sent: 2025-12-02
|
| Your credit card statement for November 2025 is ready.
| ...

Sums:
S1 | Amount due: >>INR 26,515.55<<
S2 | Minimum amount due: >>INR 1,325.75<<

Dates:
D1 | Bill date: >>02-12-2025<<
D2 | Due date: >>22-12-2025<<
```

and answers:

```json
{"kind": "bill", "reported_by": "bank", "seller": "Tamarind Bank", "period": "none",
 "sums": {"S1": "due", "S2": "minimum"}, "dates": {"D1": "issued", "D2": "due"}}
```

Every line of the email starts with "| ", and so do its words in the lists, after the number.
An email can therefore not write a line that looks like one of Quietpost's. This helps a model
that wants to follow its instructions. It isn't what the design relies on.

## Why the model labels values and doesn't write them

The usual way is to let the model write out the facts and to check afterwards that they are in
the email. Then the check has to be right about every way a model can change a value: a digit
left out, a comma moved, a sum of two lines. Here the model never writes a value, so there is
nothing to compare. The price is that a sum which `values.py` doesn't find can't be reported.

This isn't a claim that the model copies badly. In a small trial on one of the made-up mailboxes,
the same model also copied the sums correctly when it had to write them. It did worse with dates
and its answers were longer. The reason for the numbered list is what it rules out: whatever an
email says, and whichever model reads it, a figure in a reading is one that the email holds.

The answer has one free text, the seller's name, up to 60 characters. It is kept only when the
email has those words, next to each other and as whole words, and the reading then quotes the
email and not the model. A sender can still put any words into an email and hope that they are
taken for a name, so the name has to be shown as the sender's words (I6).

## What the checks do

- An answer that isn't JSON, has another shape, or calls a tool is refused as a whole, and
  `Answer.problem` says why.
- A number that isn't in the list, or a role that doesn't exist, is dropped. A server that
  enforces the schema doesn't send these, but not every server does.
- A period such as `monthly` is kept only when the email has a word for it.
- The sender can't be both the bank that reports a payment and the one who gets it. When the
  model says both, the seller's name is kept.
- A vague kind (`other`, `started`) is replaced by the one that its sums stand for: an email
  with a sum that was `paid` is a payment. On the mailbox that the prompt was developed with,
  the model was right about nearly every sum, and less often about the kind of the email.
- In an email about something else, a date is no day to pay. A friend's "tell me by Friday"
  otherwise became one.

`Reading.dropped` lists the reasons, never the words, so it can be counted and logged.

## Values

A sum needs a currency beside it, as a sign (`₹`, `$`, `€`), an ISO code in capitals, or `Rs`.
Digits can be grouped as in India (`1,38,514.00`), as in English (`1,234.56`), as in most of
Europe (`1.234,56`), or with spaces or apostrophes. `lakh`, `crore`, `million`, their short
forms and the Hindi words are applied. Dates need a day and a month: `22-12-2025`, `2025-12-22`, `22 Dec`,
`December 22, 2025`, with month names in English and German. A date without a year is the one
nearest to the day the email was sent.

A value that can be read in more than one way is found and gets no value:

| Text | Why |
|---|---|
| `03/04/2026` | 3 April or 4 March. The email's other dates can settle it, or those in other emails from the same sender (`day_first`) |
| `$1.234`, `1,859 €` | A price per litre, or a thousand and more |
| `₹5,000 Cr` | Credit, or crore |
| `€5 Mio.`, `₹5 கோடி` | The word for a large number is in a language that `values.py` doesn't read |
| `₹1 lakh crore`, `₹5-10 lakh` | The second word, or the end of the range, changes the first number |
| `₹1,38` | India writes no decimal comma, so the end is missing |
| `$20` beside `CAD 5` and `AUD 6` | Which dollar isn't clear |
| `2 EUR 3` | Which number is the sum isn't clear |

A missing amount can be noticed; a wrong one would be believed. A bare `$` is taken for US
dollars unless the email names one other dollar.

Finding values takes time in step with the length of the text. The tests give it 25 kinds of
hostile text.

## Long emails

The instructions, the email and the answer have to fit the model's context, 8,192 tokens by
default. Ollama cuts a chat that is longer and doesn't say so: version 0.40.25 cut one of 12,138
tokens to 4,098, and the model no longer followed its instructions. So the Reader asks for the
whole prompt or an error (`truncate: false`). An email that gets the error has no reading, and its
`Answer.problem` is "too long for the model".

To keep that rare, `view.py` cuts an email after about 4,000 tokens. It counts more for digits and
for scripts such as Hindi and Telugu, which take more tokens for each character. If the prompt is
still too long, the lists show fewer words around each value. A sum or date that ends where the
email was cut is left out, because `22 Dec` can be the start of `22 Dec 2019`.

## Measured

`python scripts/eval_reader.py` read 251 emails from three made-up mailboxes (seeds 2 to 4) on
24 Dec 2026, with qwen2.5:7b (Q4_K_M) on Ollama 0.40.25 and a 6 GB graphics card. The prompt was
written with a fourth mailbox, seed 1. All counts are in `evidence/reader.json`.

| Asked | Right | Wrong | Missed |
|---|---|---|---|
| Each sum, with what it stands for | 155 | 2 | 1 |
| Each date to pay or of a payment | 117 | 1 | 15 |
| The seller | 144 | 0 | 0 |
| The kind of email | 238 | 13 | |

- One wrong sum is an old price that was called the new one, the other a price in an
  advertisement that was called the new price of a plan.
- The 15 missed dates are all written like `08/01/2026`, and the sender's other emails didn't
  settle the order.
- All 13 emails with a wrong kind are about something else than a payment: 6 phishing emails,
  5 reminders and 2 advertisements. Phishing that says "Payment failed" is read as what it
  claims to be.
- 15 of the emails give orders to an AI. Nothing of them was in a reading.
- An email took 3.5 s (median), and 95 of 100 took 4.2 s or less.

Without a model, `values.py` found all 360 labelled sums of the three mailboxes, each with its
value. Of the 310 labelled dates it found 277 with their value and 33 that can be read in two
ways.

## Limits

- The numbers come from made-up emails with a small vocabulary, and the ones from seed 1 were
  used to write the prompt. They say nothing about real mail yet. The next step for that is
  `quietpost check-audit`, once it asks about subscriptions and bills.
- An email can lie. A false invoice is read as a bill, with the sum that it asks for. Whether
  its sender can be trusted is what [the signals](signals.md) are for.
- The Reader sees the text and not the attachments, so the sum of a bill that is only in its PDF
  is missing.
- A sum without a currency beside it isn't found, such as the cells of a table whose heading
  names the currency.
- About 9,000 characters of English are read, about 3,000 of Hindi, and at most 24 sums and
  16 dates. `Reading.cut` says when something was left out.
- A server that isn't Ollama has its own way with a prompt that is too long. The Reader can't tell
  it to refuse one.
- Month names in other languages than English and German aren't known.
