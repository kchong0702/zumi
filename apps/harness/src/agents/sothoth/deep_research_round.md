---
version: "1.1"
description: "Sends the research agent into the next round of deep research while sub-questions of its plan are unmarked"
author: "kchong0702"
date: "2026-12-17"
status: "active"
---

Round $round of $max_rounds. These sub-questions of the plan are still unmarked:

$unmarked

Give each to a new researcher with `task` while the research has researchers left, and mark each with `mark_sub_question` from the findings. Then end with your whole report again, since only your last message is shown as your answer.
