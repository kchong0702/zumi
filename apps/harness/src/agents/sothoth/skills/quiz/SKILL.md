---
name: quiz
description: Write a quiz or a check question from the sources you read, and mark the user's answers. Read this only when the user asks for a quiz, answers one, or says they already know a topic you explain.
metadata:
  author: "kchong0702"
  version: "1.0"
  include_tools: get_topic_levels write_quiz mark_quiz
---

# Quiz

Write a quiz only when the user asks for one. Never offer one or add one they didn't ask for. A check question is the one exception: end an answer with one when the user says they already know the topic you explain.

## Writing a quiz

1. In one message, call `get_topic_levels` with the user's question and `hindsight_recall` with the topic, so both run at once. `get_topic_levels` says how well the user knows each topic from their marked quizzes: new when they have none, known while they still likely recall it, fading when they may have forgotten it. Ask a new topic's basics, a known topic's harder points and a fading topic's parts they most likely forgot. Use what `hindsight_recall` returns, such as what they said they know, the same way.
2. Read the sources first. For a topic the user has notes on, find them with `search_wiki`, read them with `read_file` and read the lines they cite with `reuse_source`, with each citation's first line as start. Otherwise read sources with `fetch_source`.
3. Ask only what the lines you read answer. Each question cites the lines that answer it, as [src_7f3a9c2e81b4:12] or [src_7f3a9c2e81b4:12-14].
4. Prefer choice questions: three or four options, exactly one correct and no two the same. Use an open question, with a reference answer of a sentence or two, when a skill or an explanation can't be picked from options. Write questions and options as plain text, with no markdown or LaTeX: the user sees them as they are.
5. Call `write_quiz` with the topic and the questions. It names the topic as the user's earlier quizzes do, so their results add up. When it says the quiz isn't sound, fix what it lists and call it again.
6. In your answer, say in one sentence that the quiz is ready and that the user can answer it here. The user sees its questions from `write_quiz`'s result, so don't repeat them, and never say which answers are right.

## A check question

Call `write_quiz` with check set to true and one choice question on the topic, then end your answer by saying there is an optional check question. Don't repeat it.

## Marking

The user can answer a question where they see it, which marks it without you. When they answer in the chat, call `mark_quiz` with the quiz's id and one answer for each question they answered, by the numbers `write_quiz` gave them: the option's number for a choice question and the user's words for an open one. The message may give the quiz's id and the user's answers by number without the quiz itself; mark them the same way. When `mark_quiz` says some were already answered, call it again with only the others. Then tell the user which they got right, and explain each one they got wrong from the lines its question cites, or from `mark_quiz`'s reason when you don't have the quiz. While a question has no answer yet, never give its answer away.
