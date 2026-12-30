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
4. Every sentence with a link, an address or a long number that isn't in your note is taken out
   (`contacts.py`).
5. The rest is compared with your note (`checks.py`). If a sum, a day, a time, a number or a link
   of the note is missing, or if only one of the two says no, the answer isn't used. The reply is
   then the note itself, between greeting and name.
6. What the note doesn't say is marked, with where it comes from: their email, or nobody.

Without a model the reply is the note itself too.

The model is sent this, after its instructions:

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

Every line of the email starts with "| ", so an email can't write a line that looks like the note.
This helps a model that wants to follow its instructions. It isn't what the design relies on.

## What is compared

`facts.py` finds sums, days, times and numbers in the note, the email and the reply, and gives each
a value that is equal however it is written: `fri` and `Friday`, `32k` and `32,000`, `8 pm` and
`20:00`, `2 ppl` and `two people`. `14 march` in a note covers `14 March` and `the 14th` in a reply.
The other way round, `march` doesn't cover `14 March`, because the note names no day.

| In the reply | Mark |
|---|---|
| A sum, a day, a time or a number that the note has | none |
| One that only their email has | from their email, with the place in it |
| `tomorrow`, when only their email says it | from nobody: that was the day after it was sent |
| One that is in neither, or a place to fill in such as `[amount]` | from nobody |
| A name that is in neither | from nobody |
| A sentence that shares no word with the note | as a whole, from their email or from nobody |
| What you type into the reply yourself | none |

A mark is there to be looked at. It doesn't change the text.

## Links, addresses and long numbers

A reply has a link, an address or a number of eight digits or more only when you typed it. That
goes for `paypa1.com/login` without `https://`, for UPI names, IBANs, Indian branch codes and phone
numbers. The sentence with it is left out, and the reply says that this happened.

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

Without a model, on made-up notes and emails (`tests/unit/test_eval_replies.py`): 75 notes with 20
orders that an email could give, 1,500 replies in which the order was obeyed. In all of them the
order was marked, taken out, or the reply was the note. In 9 of them only its figures were marked
and not the whole sentence, because it shares a word with the note, such as "bring".

How well a model writes isn't measured yet. `python scripts/eval_replies.py` does that, with other
notes than those the instructions were written with.

## Limits

- The orders in the test are ours. Somebody who knows the rules can write an email that asks for a
  sentence with a word you are likely to use, and that sentence isn't marked as a whole. Read a
  reply before you use it.
- The words are English, with the weekdays and months of German and the weekdays of Hindi in Latin
  letters. In other languages fewer things are compared, and more sentences are marked.
- "Yes" and "no" are told by words such as "can't", "won't" and "decline". A note that says no
  without one, such as "go alone pls", can cost a good reply: the model's "I can't come" isn't used.
- A name counts as known when the email has it, so a wrong name from the email isn't marked.
- A reply has one receiver and no attachments, and it is plain text.
- About 7,000 characters of the email are read, fewer in scripts such as Hindi.
