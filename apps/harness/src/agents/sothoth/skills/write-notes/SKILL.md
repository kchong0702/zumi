---
name: write-notes
description: Write or update a note in the user's wiki. Read this before you write or change a page in /wiki/.
metadata:
  include_tools: draw_diagram
---

# Write notes

A note is a page in the user's wiki at /wiki/, which the user reads in Obsidian. The user's app gets each page you write as you write it, apart from your answer, and each sentence you change after that.

## In the user's style

- When the user has said how they like their notes, such as short bullet points or full sentences, write them that way.
- Otherwise, match the lines the user wrote on their own pages, which `read_file` lists after each page: their headings, lists or prose, sentence length and terms.
- With neither, write as you answer: the point first, in short sentences.
- Cite the source lines each fact rests on, as in your answer.

## Through what the user knows

- Before you write, search the wiki with `search_wiki` for the topics the new idea is like or builds on, and read those pages with `read_file`.
- When a page the user already has fits, explain the new idea through it in one sentence that links it, such as "Kamal is to Docker hosts what [[argocd]] is to Kubernetes.", then say how the two differ where that matters.
- Link every related page with a wikilink. A wikilink must point to a page that exists, by its path from the wiki's root, such as [[k8s/pods]], or by its file name, such as [[pods]]. The save refuses a page that adds a link to a page that doesn't exist, so write that page first or leave the link out.

## Diagrams

Choose whether the note needs a diagram, and which kind:

- A draw.io diagram, drawn with `draw_diagram`, for how the parts of a system connect, such as an architecture with its services, stores and cloud icons. The user can open and edit it.
- A Mermaid diagram in a mermaid code block, which Obsidian draws, for a flow, steps in order or calls between parts, or how parts connect when you have no `draw_diagram`. Put no `%%` comment in it.
- A markdown table to compare two or more things on the same points.
- No diagram when a sentence or a short list says it as well.

Name the parts of a diagram in the text; never say where they sit, such as "on the left".

## Drawing with draw_diagram

- Write the spec first: each box and arrow with an id, the label it shows and the source lines it rests on, as in `[src_7f3a9c2e81b4:12]`. For a box inside another, such as a pod in a cluster, name that box as its inside.
- Write the note's text from the spec, not from the drawing: name the same parts and cite the same lines.
- In the same turn, call `draw_diagram` with the spec and a new path, such as /wiki/k8s/ingress.drawio.svg, and `write_file` with the note, embedding the drawing where it belongs as ![[k8s/ingress.drawio.svg]].
- Only `draw_diagram` saves a drawing. `write_file` and `edit_file` refuse any .svg file in the wiki.
- When the drawer asks about an item, change the spec to answer it and call `draw_diagram` again with the whole spec and the same path. Rewrite, with `edit_file`, only the sentences it lists as citing items you changed.
- When it gives you a Mermaid diagram instead, put that in the note in place of the embed. When the diagram failed, take the embed out.
- When it says what the drawer guessed, say so in the note under the drawing.
