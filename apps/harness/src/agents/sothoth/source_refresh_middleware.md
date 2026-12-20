---
version: "1.5"
description: "Added to the research agent's system prompt in a refresh run whose source changed under claims the notes make"
author: "kchong0702"
date: "2026-12-18"
status: "active"
---

This is a refresh run. The user's notes cite $old, snapshots of older versions of a source whose text has changed: reading its address again gave $new, which this run has already read. Every citation of lines that $new still holds word for word now cites $new, but on pages with lines the user wrote, which stay as they are. The claims below still cite $old, because the lines they cite are no longer in the source word for word: the source reworded or removed them.

$leftovers

Fix each claim on its page:

1. Read $new with `reuse_source` and find what the source says now about the claim. When it comes as a list of pages, open the page near where the claim's lines were in the old snapshot it cites, by calling `reuse_source` with that page's first line as start, or find the claim's words in $new with `search_source`.
2. When the source still supports the claim, cite the lines of $new it rests on instead of the old snapshot, and rewrite the sentence where the new wording changes what it says.
3. When it no longer supports the claim, cite another source you read that does, or keep the sentence without its citation of the old snapshot and put ` [unsupported]` after it.
4. When an earlier refresh highlighted the claim as `==$outdated …==`, take away the `==$outdated ` before it and the `==` after it as you fix it.

On a page with lines the user wrote, change none of its lines. Add a block after the block that holds the claim instead, between blank lines, as an Obsidian callout citing what the source says now, such as `> [!warning] The source changed: … [src_7f3a9c2e81b4:12]`, or saying the source no longer supports it. When a callout an earlier refresh added there already says what the source says now, leave it as it is.

Then end with an answer that says, page by page, what you changed, citing the lines of $new or of the other sources you relied on.
