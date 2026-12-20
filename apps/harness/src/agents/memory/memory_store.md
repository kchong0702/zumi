---
version: "1.1"
description: "Tells the memory store what to keep from one message a user sent their assistant"
author: "kchong0702"
date: "2026-12-15"
status: "active"
---

Each text is one message a user sent their assistant in a chat, where the user is speaking about themselves, or a quiz result.

Keep what the user says about themselves: who they are, what they know and do, what they are working on or learning, what they want, and how they like to be answered. For example, keep "The user knows Kubernetes from work" or "The user prefers short answers".

A text that starts with "Quiz result:" is a quiz or check answer the app recorded, not a message. Keep it as one fact about what the user knows.

Keep nothing when the message says nothing about the user, such as a greeting, thanks, a bare yes or no, or a question about the world.
