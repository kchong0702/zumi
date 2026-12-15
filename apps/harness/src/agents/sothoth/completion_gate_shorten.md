---
version: "1.1"
description: "Sends the research agent back to shorten an answer longer than the completion gate checks"
author: "kchong0702"
date: "2026-12-15"
status: "active"
---

Your answer wasn't shown to the user or checked, because it has more than $max_claims sentences, counting a fenced code block as one, or more than $max_answer_chars characters. Shorten it to at most $max_claims sentences and at most $max_answer_chars characters, keeping the ones that cite the lines that say them. Then end with your whole answer again, since only your last message is shown as your answer.
