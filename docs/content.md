# Documents and messages

Larkfield's documents and Slack messages never contain a typed fact. Writers put in a
placeholder, and the value is filled in when the content is built. The build also
records which facts a text contains and in which section. These records are the correct
answers for measuring retrieval later.

| Placeholder | Result |
| --- | --- |
| `{{OPE-002}}` | the value on the date of the text, so an older text gets the earlier value |
| `{{OPE-002:0}}` | the first of the fact's other accepted forms, such as "four days" |
| `{{^OPE-002}}` | the same as without `^`, starting with a capital letter |
| `{{OPE-002:before}}` | the earlier value, mentioned as history in a newer text |
| `{{orders:2026-05.billed}}` | a figure computed from the generated orders, for finance documents only |

## Older documents

Some documents state a value that has changed since. A newer document always has the
current value. Only half of the older ones are marked as superseded.

## What the checks refuse

`make check` runs these rules on all content:

- a restricted fact in a text that somebody without access can read, including titles,
  authors and channel names
- the name of a key account outside finance and executive content
- a number that comes from no fact, no order and not from the short list of harmless uses
  in `content_checks.py`
- a word that an unanswerable topic rules out
- a fact that was not true or not known on the date of the text
- an earlier value that reads as if it were current
- a Slack message whose author is not a member of the channel
- a paragraph in more than 3 documents, or two documents that share too many phrases

The rules look for the search terms of facts and for numbers. They cannot tell whether a
sentence hints at a secret in other words, so new content still needs a careful reader.
