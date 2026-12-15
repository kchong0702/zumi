---
version: "1.0"
description: "Sent to the research agent when it ends a refresh run with claims still citing the old snapshot on pages it may change"
author: "kchong0702"
date: "2026-12-15"
status: "active"
---

These claims, on pages you may change, still cite $old:

$remaining

Fix each one as this refresh run's instructions say: cite the lines of $new or of another source you read that support it, or keep the sentence without its citation of $old and put ` [unsupported]` after it. You are sent back like this at most $max_repairs times in a refresh run. After that, code highlights each claim still citing $old as `==$outdated …==` on its page, and tomorrow's refresh tries again.

Then end with your whole answer again, since only your last message is kept as it.
