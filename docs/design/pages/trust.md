# The Trust page

`/trust`: `ui/src/components/trust/`. Its first section, Connections, was built on
24 Dec 2026. The agent's tools and the search of its memory were there since 30 Nov. It
follows [the interface's design](../ui.md). This note holds what is particular to the page,
and here it wins.

## The stamps

Three, each linked to its section: the connections made, two stamps wide, with the refused
ones named in words; the agent's tools; and the conversations kept. The words say
"connections from Quietpost", because the record holds only those. With a connection in the
record, a postmark has the date of the newest one, and it is there only while every entry
matches the one before it.

## Connections

It shows the record that [`trust/ledger.py`](../inbox.md#the-record-of-connections) keeps,
in this order:

1. How many connections went to other computers, since when, how many today, and how many
   were refused. When every entry still matches the one before it, the same paragraph says so.
2. If one doesn't, an error that names the first such entry, and the same words in its row
   if the entry is still there.
3. The connections and the refusals, the newest first: when; the host, with its address and
   port below it; and what it was for, with the rule that let it through or stopped it. Ten
   at first, and 50 more with each "Show older connections".
4. What the list leaves out, and the file it is in.

## Rules for this section

- A refused connection is marked with a cross and the word "Refused", and not in red. Red
  means that something needs you, and here the guard did its job.
- Two things are red: a record that was changed, and a connection that Quietpost didn't open
  itself (`other`), because no rule applied to that one.
- A host name can come from a page or a prompt, so it is always in the mono typeface, as a
  string to check, and never part of a sentence.
- An address isn't given when it isn't known. Through a proxy, the proxy looks the name up.
- The section never says that nothing left this computer, only that Quietpost made no
  connections: the paragraph at its end says what the list can't see.
- When the file can't be read, the error says that Quietpost connects to no other computer
  until it can, and how to start a new record.

## The line in the rail

"Left this computer: 3 connections today", which links to this page. The count is asked for
again when the page changes, after the breach list was asked for and after an answer from
the agent. If the record can't be read, the line says "See the record", and the page says
what is wrong.
