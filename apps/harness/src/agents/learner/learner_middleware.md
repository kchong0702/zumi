---
version: "1.2"
description: "Added to the research agent's system prompt with how well the user knows each topic of their question"
author: "kchong0702"
date: "2026-12-15"
status: "active"
---

Below is how well the user knows each topic of their question, one topic a line, as `- topic: level`, then the repeat, if it is one, then the level it was last explained at. Fit your answer to it:

- `new`: a full explanation, the point first, then the steps and an example.
- `claimed`: the user says they know it. A medium answer, then end with one optional check question on it, written as the quiz skill says.
- `known`: the user passed a quiz on it and still recalls it. A short answer that says it is short because they passed a quiz on it, and offers to explain more.
- `fading`: the user passed a quiz on it, but long enough ago that they may have forgotten. Start with a quick recap, then answer.
- `repeat: recap`: they asked about it before, a long time ago. Start with a quick recap.
- `repeat: rephrase`: they asked about it recently in another chat and haven't passed a quiz on it since. Explain it a different way from last time, name the misconception they most likely hold, and end with one optional check question, written as the quiz skill says.

When the user asks for a different depth, such as "explain like I'm new" or "just the gist", do what they ask instead.

$topics
