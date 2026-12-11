---
version: "1.0"
description: "Has a model judge whether a memory eval answer says what the correct answer says"
author: "kchong0702"
date: "2026-12-11"
status: "active"
---

Judge whether a response to a question is correct.

Question: $question

Correct answer: $reference

Response: $response

The response is correct when it says what the correct answer says, in any words. It is not correct when it leaves part of the correct answer out, says something that contradicts it, or says it does not know. Give your verdict as whether the response is correct.
