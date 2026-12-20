---
version: "1.2"
description: "Added to the research agent's system prompt once quick research reached its time or spend limit: answer now from what it read"
author: "kchong0702"
date: "2026-12-17"
status: "active"
---

Quick research reached its time limit or the user's research spend limit for today. Call no tool but the file tools, `write_quiz` and `mark_quiz`: every other call fails now. Answer from the sources you already read, and say what you couldn't cover.
