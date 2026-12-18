---
version: "1.1"
description: "Sent to the research agent when it ends a refresh run with claims still citing an old snapshot on pages it may change"
author: "kchong0702"
date: "2026-12-18"
status: "active"
---

These claims, on pages you may change, still cite $old:

$remaining

Fix each one as this refresh run's instructions say: cite the lines of $new or of another source you read that support it, or keep the sentence without its citation of the old snapshot and put ` [unsupported]` after it. You are sent back like this at most $max_repairs times in a refresh run. After that, code highlights each claim still citing an old snapshot as `==$outdated …==` on its page, and a refresh the next day tries again, at most $max_refresh_retries times after the first.

Then end with your whole answer again, since only your last message is kept as it.
