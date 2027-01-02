---
name: pull-request
description: >
  How to write a pull request's title and description: a bold statement of
  what it does, why, how with a diagram, what was shown and not shown, and the
  records folded away. Load before opening a pull request or rewriting its
  description, in any repository. A repository's own pull request template
  wins where it differs.
---

# Pull request

A description is read twice: in ten seconds by someone deciding whether to look, and in full by the
person reviewing. Write it in that order. It is true of the whole pull request as it stands, so
rewrite it when you push more; how the branch got here belongs in the commits. The one exception is a section another skill keeps in the description for a script to read, such as `ship-it`'s "Changed after review notes".

## Title

What changes, in under 70 characters, in plain words. No ticket number alone, no "fix stuff", no
list of files.

## Layout

These parts, in this order. Leave out a part with nothing in it, except "Shown" and "Not shown".

1. **The statement.** The first line, in bold: one sentence that says what the pull request does,
   in the present tense. A reader who stops here knows what merging it changes. No heading above it.
2. **`## Needs your decision`**, only when something waits on a person. One entry for each: the
   question, the options, and what was done for now. It comes first because it is the only part
   that asks the reader to act.
3. **`## Why`**. The problem or the request, in the reader's terms, with a link to the story or
   issue. Not what the code does.
4. **`## How`**. A diagram, then the detail.
   - Draw the diagram when the change adds, removes or rewires parts: modules, services, steps of a
     flow, states. Leave it out for a change inside one part, where it would only restate the text.
   - The diagram shows the change, not the whole system: the parts the change touches and their
     neighbours, with what is new or changed marked as such.
   - Keep it as text in a `mermaid` block, which GitHub draws. At most about a dozen nodes. Put a
     label that holds anything but letters, digits and spaces in double quotes; a diagram that
     fails to parse shows as an error.
   - Then the detail in words, by part and not by file. The diff already lists the files.
   - Where the change rests on something that must stay true, end with one line that begins
     "Must not break:". Only for a real one.
5. **`## Shown`**. Each check as the command and its result: the count, and the commit it ran on.
6. **`## Not shown`**. What was not checked, as plainly as what was. If every check ran, say what
   the checks do not cover. Never empty, and never left out.
7. **`## Unresolved`**, only when a known problem ships: what it is and why it was left.
8. **The records**, each folded shut, for what a reader looks up and does not read through:
   decisions made without asking, findings that were fixed or left, a table of criteria and their
   tests. The summary line names it and counts it.

   ```
   <details>
   <summary>Decisions made alone (3)</summary>

   - ...

   </details>
   ```

   Keep the blank line after the summary, or the list inside does not render.
9. An attribution, when the harness gives one, goes last.

Nothing goes in a comment that could go here: a comment notifies everyone watching, and a merge
keeps the description, not the comments.

## Shape

````
**Retries a failed upload three times before it gives up.**

## Why

Uploads over a mobile connection fail about once in twenty, and today one failure loses the file (#412).

## How

```mermaid
flowchart LR
  client --> upload
  upload -->|fails| retry["retry, new"]
  retry -->|up to 3 times| upload
  retry -->|still failing| error["error to the client"]
```

The upload step now hands a failure to a retry step, which waits and tries again ...

Must not break: an upload is never stored twice.

## Shown

- `npm test` on `3f1c2ab`: 212 passed.

## Not shown

- A real mobile connection. The tests cut the connection in a fake.
````
