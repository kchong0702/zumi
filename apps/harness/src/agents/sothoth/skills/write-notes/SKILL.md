---
name: write-notes
description: Write or update a note in the user's wiki. Read this before you write or change a page in /wiki/, which you do only when the user asks for a note or a save, or another instruction tells you to.
metadata:
  include_tools: find_images save_image draw_diagram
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

## Visuals

When a visual explains the idea better than words, show one, in this order, a moving one first:

1. The part of a YouTube video that explains it. Read the video with `fetch_source`, choose the caption lines that explain the idea, and write the part as an iframe, a blank line, then those lines as `fetch_source` showed them, each after `>`, the last ending with their citation:

   ```
   <iframe src="https://www.youtube-nocookie.com/embed/<video id>?start=62&end=71"></iframe>

   > [1:02] A pod is the smallest unit Kubernetes runs.
   > [1:06] Its containers share one network. [src_7f3a9c2e81b4:12-13]
   ```

   Set start to the time of the first line you quote, in seconds, and end to the time of the line after the last one, so the part plays exactly those lines; leave out `&end=` when the last line you quote is the transcript's last. You may leave out lines between the first and the last. The save refuses a part whose quoted lines aren't the transcript's, whose times aren't those lines' times, or whose video YouTube won't embed.

2. An image found online, such as a GIF or a diagram. Search Wikimedia Commons with `find_images`, then Openverse when Commons has none that fits; set gif when an animation would show it best. Save the one that fits with `save_image`, and show it with the two lines it gives you, as they are: its embed, and right under it its Source line, which names where it came from, who made it and its licence.
3. A diagram of your own, as below.

Show no other media from the web: the save refuses an image or HTML media from a web address, and a saved image without its Source line right under it.

## Diagrams

Choose whether the note needs a diagram, and which kind:

- A draw.io diagram, drawn with `draw_diagram`, for how the parts of a system connect, such as an architecture with its services, stores and cloud icons. The user can open and edit it.
- A Mermaid diagram in a mermaid code block, which Obsidian draws, for a flow, steps in order or calls between parts, or how parts connect when you have no `draw_diagram`. Put no `%%` comment in it.
- A markdown table to compare two or more things on the same points.
- No diagram when a sentence or a short list says it as well.

For an equation, a plot or a maths animation, read `maths-visuals` too.

Name the parts of a diagram in the text; never say where they sit, such as "on the left".

## Drawing with draw_diagram

- Write the spec first: each box and arrow with an id, the label it shows and the source lines it rests on, as in `[src_7f3a9c2e81b4:12]`. For a box inside another, such as a pod in a cluster, name that box as its inside.
- Write the note's text from the spec, not from the drawing: name the same parts and cite the same lines.
- In the same turn, call `draw_diagram` with the spec and a new path, such as /wiki/k8s/ingress.drawio.svg, and `write_file` with the note, embedding the drawing where it belongs as ![[k8s/ingress.drawio.svg]].
- Only `draw_diagram` saves a drawing. `write_file` and `edit_file` refuse any .svg file in the wiki.
- When the drawer asks about an item, change the spec to answer it and call `draw_diagram` again with the whole spec and the same path. Rewrite, with `edit_file`, only the sentences it lists as citing items you changed.
- When it gives you a Mermaid diagram instead, put that in the note in place of the embed. When the diagram failed, take the embed out.
- When it says what the drawer guessed, say so in the note under the drawing.
