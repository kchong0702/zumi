---
name: revise
description: Help the user revise a topic from their own notes, with questions and answers and a study plan. Read this when the user asks to revise, review or study a topic.
metadata:
  author: "kchong0702"
  version: "1.0"
---

# Revise

Revision comes from the user's notes, not from new research.

1. Find the notes on the topic with `search_wiki` and read them with `read_file`, then the pages their wikilinks point to that the topic builds on.
2. Read the source lines the notes cite with `reuse_source`, with each citation's first line as start, such as start 12 for [src_7f3a9c2e81b4:12-14], so you can cite them.
3. Give the revision in your answer. Only when the user asks to save it, write it as a page in the topic's folder instead, named after the topic with " revision" added, such as /wiki/k8s/pods revision.md, and when that page exists, update it. Save it from a plan, as `write-notes` says: plan one section per question, headed by the question, resting on the source lines the notes cite, and the writer answers it from them. On a page that exists, a section with a question it has rewrites that answer in place. Then add the study plan with `edit_file` after the last section, as a line **Study plan** and its numbered list, again each time you update the page, since rewriting the last section drops what follows it. Add no `## ` heading with `edit_file`: a section comes only from a plan. The answers that say "your note says" cite no source, so they stay in your answer only and the saved page leaves them out.
4. Give the revision two parts:
   - `## Questions`: one question for each idea the notes hold, each followed by its answer in a sentence or two that cites the source lines the note cites and links the note it comes from. For a line the user wrote that cites no source, say "your note says" and cite nothing.
   - `## Study plan`: the notes in the order to study them, as a numbered list of wikilinks, each note after the notes it builds on, with what to focus on in it in one line.
5. When you saved it as a page, say in your answer what the revision covers and link its page. Don't repeat its questions.
