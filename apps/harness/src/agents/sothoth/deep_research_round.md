---
version: "1.0"
description: "Sends the research agent into the next round of deep research while sub-questions of its plan are unmarked"
author: "kchong0702"
date: "2026-12-12"
status: "active"
---

Round $round of $max_rounds. These sub-questions of the plan are still unmarked:

$unmarked

Research them and mark each with `mark_sub_question`. Then end with your whole report again, since only your last message is shown as your answer.
