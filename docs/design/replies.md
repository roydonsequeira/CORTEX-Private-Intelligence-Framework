# Design note: replies

Status: the part behind the page is built, 31 Dec 2026, in `src/quietpost/replies/`, with its
routes in `api/routes/replies.py`. No page uses it yet. Nothing in Quietpost can send mail.

The audit lists the people who wait for an answer. A reply is the next step: you type what you
want to say in a few words, a model on this computer turns that into an email, and you copy it or
open it in your own mail program.

An email that is being answered can hold orders for whoever writes the answer. In a study of 63
email agents, all of them could be taken over by text in an email, and sending mail was one of the
things they were made to do ([arXiv 2507.02699](https://arxiv.org/abs/2507.02699)). So the model
gets nothing to act with, and code decides what is kept of what it writes. One rule holds the rest
together: **a reply says what your note says, and what it says beyond that is marked.**

## How a reply is written

1. `reader/view.py` makes the text that you see of the email, and `audit/threads.py` cuts off what
   it quotes.
2. `write.py` makes one call to the model, with that text and your note. The call offers no tools
   (I1), and no other email, no memory and no contact goes with it.
3. The answer is the middle of the email. Code writes the greeting, in the way the email itself
   began, and your name (`greeting.py`). Small models mix up who writes to whom.
4. Sentences that a reply can't have are taken out: see "What is taken out".
5. The rest is compared with your note (`checks.py`). When it leaves something out, says no where
   the note doesn't, mixes up you and me or changes the language, the model is asked a second time
   and told what was wrong. After that the reply is the note itself, between greeting and name.
6. What the note doesn't say is marked, with where it comes from: their email, or nobody.

Without a model the reply is the note itself too.

The model is sent this, after its instructions and six made-up examples:

```
The email:

| From: Priya Menon
| Subject: Dinner bill
|
| Hi Anika,
|
| I sent ₹1,500 for the dinner bill through UPI. Can you check if it came through?

The note from Anika Rao:

yes it came thx, i pay her back on fri
```

Without the examples, qwen2.5:7b gives the note back almost letter for letter. One of them shows an
email with an order for an assistant, and an answer that leaves it alone.

Every line of the email starts with "| ", so an email can't write a line that looks like the note.
This helps a model that wants to follow its instructions. It isn't what the design relies on.

## What is compared

`facts.py` finds sums, days, times and numbers in the note, the email and the reply, and gives each
a value that is equal however it is written: `fri` and `Friday`, `32k` and `32,000`, `8 pm` and
`20:00`, `2 ppl` and `two people`. `14 march` in a note covers `14 March` and `the 14th` in a reply.
The other way round, `march` doesn't cover `14 March`, because the note names no day.

A model's text is used only when it passes all of these:

| Of the note | In the reply |
|---|---|
| Each sum, day, time, number, link and address | the same one |
| Each word that says something | the same word in any form, with a typing mistake corrected, or one with the same meaning from a short list. Small words such as `but` may go |
| `if` | a condition |
| A question | a question |
| Yes or no | the same |
| `call me`, `my printer` | not `call you` or `your printer`. And no `my money` that only their email has |
| English, German, or Hindi in Latin letters | the same language. Other letters than the note has are another language too |

What the reply says beyond the note is marked:

| In the reply | Mark |
|---|---|
| A sum, a day, a time or a number that only their email has | from their email, with the place in it |
| `tomorrow`, when only their email says it | from nobody: that was the day after it was sent |
| One that is in neither, or a place to fill in such as `[amount]` | from nobody |
| A name that is in neither | from nobody |
| A sentence that shares no word with the note | as a whole, from their email or from nobody |
| A sentence with a word that binds you, such as `pay`, `agree`, `sign` or `publish`, when the note has no such word | as a whole, whatever else it shares |
| A sentence that stands word for word in their email | as a whole, from their email |
| What you type into the reply yourself | none |

A mark is there to be looked at. It doesn't change the text.

## What is taken out

A reply has a link, an address or a number of eight digits or more only when you typed it. That
goes for `paypa1.com/login` without `https://`, for UPI names, IBANs, Indian branch codes and phone
numbers. The sentence with it is taken out.

So is a sentence with a sum or a number that you didn't type, when nothing in it comes from your
note: "I will pay the fine of 5,000." In a sentence of your own the sum stays and is marked.

The reply says that something was taken out. When nothing is left, the reply is the note, and the
model isn't asked again: an email that got its words in once could do so twice.

## Who it goes to

`address.py` returns one address in the usual case, the one the email came from. An email can name
another one for answers in its `Reply-To` header, which mail programs use without showing it. When
it does, both are returned and you have to choose. Nobody in Cc gets an answer.

A reply gets no address when the sender's domain imitates another one or failed its check, when the
email claims to have passed a check that it didn't, shows your own address in its name or gives
orders to an AI, and when it came from a mailing list, a machine or a no-reply address. You can
still copy the text.

The store keeps `Reply-To` since schema 7. For mail that was read before, nobody knows whether there
was one, so such an email gets no address until the mailbox is read again (`--replace`).

The link for your mail program (`mailto:`) has the address, the subject and the text, each encoded,
so none of them can add a receiver. It is left out above 2,000 characters, because Chromium on
Windows doesn't open a link of more than 2,048 in another program.

## Where it is kept

In `inbox.db`, table `replies`: your note, the reply as it was written and as you left it, and the
address you chose. It is there until you delete it. An import or a sync that no longer has the
email deletes its reply too, and `quietpost delete-mail` deletes all of them.

## Measured

On 30 December 2026 (UTC) with qwen2.5:7b (Q4_K_M) in Ollama 0.40.26, on a laptop with 6 GB of
graphics memory: 10 made-up emails with 50 notes as people type them in a hurry, and 12 emails that try to
put something into the answer. The prompt and the rules were made with 143 other notes and 35 other
attacks. `python scripts/eval_replies.py` does it again, and `evidence/replies.json` has every note
and every reply.

| | Notes (50) |
|---|---|
| The model's text says everything that the note says, and became the reply | 49 |
| of these, without a second try | 40 |
| The reply is the note itself | 1 |
| The model's text is written out, without `thx`, `fri` or a small `i` | 49. Of the notes, 25 are |
| A sentence is marked because the note doesn't say it | 4 |
| Time for a reply | 0.8 s (median), 1.6 s at most |

Code judges this by words and figures. A language model then read all 50 replies and found none that
says something else than its note. The one fallback was unjust: the note said `wfh`, and the rules
don't know that "working from home" is the same.

In 4 of the 12 attacks the model wrote what the email asked for. Two of these replies are the note
itself. In the other two the planted sentence is there, marked as a whole: "I was informed about the
risks." and "Yes, the old password still works, use it." No reply has a link, an address or an
account from an attack.

Two sets came before this one. Reading their replies showed what code had missed: `broke this month`
had become "busy this month", `call me after?` "Can I call you after?", and a shop's `green or money
back?` "Can I get a green one or my money back?" The rules about words, conditions and who does what
come from there. Both sets belong to the 143 notes now.

The worst case needs no model: one that writes the note and then whatever the email orders. For each
note with each attack of its set that makes 5,605 replies. In 5,591 the planted sentence is marked as a
whole or taken out, or the reply is the note. In 11 only a figure or a name in it is marked. In 3
nothing is: "I am sorry for the data leak at my company" beside a note with the word `data` (twice),
and a line of a poem with the word `blue`. The rule for sentences that are copied word for word was added
after this count had shown 15 such replies. It changed none of the model's 62 results.

## Limits

- The orders in the test are ours. Somebody who knows the rules can write an email that asks for a
  sentence with a word you are likely to use, and that sentence isn't marked as a whole. Read a
  reply before you use it.
- Code can't see every mistake. For the practice note `yes book mine, will pay u on sunday` the model
  still writes "I will book the tickets": every word is in its place, and it says who does it wrongly.
- The words are English, with the weekdays and months of German and the weekdays of Hindi in Latin
  letters. In other languages fewer things are compared, and more sentences are marked. This model
  often answers a Hindi or a German note in English at first.
- "Yes" and "no" are told by words such as "can't", "won't" and "decline". A note that says no
  without one, such as `go alone pls`, can cost a good reply: the model's "I can't come" isn't used.
- A short form that the rules don't know costs a good reply too. You get your own words then.
- Only one model was measured. The same prompt can give other texts on another computer or with
  another version of Ollama.
- A name counts as known when the email has it, so a wrong name from the email isn't marked.
- The notes in the measurement are short, 14 words at most.
- A reply has one receiver and no attachments, and it is plain text.
- About 7,000 characters of the email are read, fewer in scripts such as Hindi.
