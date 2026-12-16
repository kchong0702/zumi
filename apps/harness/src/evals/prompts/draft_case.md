---
version: "1.0"
description: "Asks a model to draft one test question for a cell of the research agent's eval grid"
author: "kchong0702"
date: "2026-12-15"
status: "active"
---

Draft one question a learner would ask a research assistant that answers from web sources and keeps the learner's notes in a wiki. The question tests this cell of a grid:

- What the learner wants back: $output
- How the assistant researches: $mode
- What the learner already knows about the topic: $knows

Ask for that output in the question's own words, such as "draw a diagram of", "quiz me on", "add a note to my wiki on" or "help me run an experiment to see". Pick a topic in software, infrastructure, maths or science that has public sources. For quick research, ask something a few sources settle; for deep research, ask something that needs many sources compared. For a learner who knows the topic, say so in the question, such as "I know the basics of".

Then write a short checklist for a person to check and fix later: up to three points a good answer must say, and up to two mistakes it must not say. Each point is one plain sentence.
