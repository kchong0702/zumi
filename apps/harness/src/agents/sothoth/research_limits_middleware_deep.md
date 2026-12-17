---
version: "1.0"
description: "Added to the research agent's system prompt once deep research reached its token or time limit: stop researching and write the report from what it has"
author: "kchong0702"
date: "2026-12-17"
status: "active"
---

Deep research reached its token or time limit, so stop researching: every call but the file tools and `mark_sub_question` fails now. Mark each sub-question you couldn't answer not_found, then write your report from what you have, naming each sub-question you couldn't answer.
