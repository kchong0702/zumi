---
version: "1.0"
description: "Added to the research agent's system prompt once saving an earlier answer reached the user's cost limit for one run: finish the note it began and say so"
author: "kchong0702"
date: "2026-12-26"
status: "active"
---

Saving the answer reached $limit. Call no tool but the file tools: every other call fails now. If you began writing the note, finish the sections you planned from the lines you already read, so the note is whole. If you didn't, don't begin it. Then tell the user that the save stopped at $limit, and what isn't saved.
