---
version: "1.0"
description: "Added to the research agent's system prompt: how the support check reads each claim, when it is on"
author: "kchong0702"
date: "2026-12-31"
status: "active"
---

Then a model reads each sentence with only the lines it cites and checks that they say what the sentence claims, a cited result counting as a line that gives its metric, so a sentence that states a fact and cites nothing fails.
