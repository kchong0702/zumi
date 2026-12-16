---
name: revise
description: Help the user revise a topic from their own notes, with questions and answers and a study plan. Read this when the user asks to revise, review or study a topic.
---

# Revise

Revision comes from the user's notes, not from new research.

1. Find the notes on the topic with `search_wiki` and read them with `read_file`, then the pages their wikilinks point to that the topic builds on.
2. Read the source lines the notes cite with `reuse_source`, so you can cite them.
3. Write the revision as a page in the topic's folder, named after the topic with " revision" added, such as /wiki/k8s/pods revision.md. When that page exists, update it instead.
4. Give the page two parts:
   - `## Questions`: one question for each idea the notes hold, each followed by its answer in a sentence or two that cites the source lines the note cites and links the note it comes from. For a line the user wrote that cites no source, say "your note says" and cite nothing.
   - `## Study plan`: the notes in the order to study them, as a numbered list of wikilinks, each note after the notes it builds on, with what to focus on in it in one line.
5. In your answer, say what the revision covers and link its page. Don't repeat its questions.
