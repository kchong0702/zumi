---
name: maths-visuals
description: Put maths in a note, as equations, plots and maths animations. Read this before you write an equation, a plot or an animation into a page in /wiki/.
metadata:
  author: "kchong0702"
  version: "1.0"
  include_tools: draw_plot animate_maths
---

# Maths visuals

## Equations

Write each equation as LaTeX between `$` signs: `$x^2$` inside a sentence, or a `$$` block on lines of its own for an equation shown apart. Obsidian renders both. When the agent ends, the save renders each equation you added with MathJax, as Obsidian does, and sends the page back with MathJax's message for each one it can't render. So:

- Use LaTeX maths MathJax knows, such as `\frac`, `\sum`, `\int`, `\sqrt` and `\begin{aligned}`. A command MathJax doesn't know fails, such as KaTeX's `\Reals` or `\darr`; write `\mathbb{R}` and `\downarrow`.
- Each equation is checked on its own, so define a command with `\newcommand`, or load an extension with `\require`, in each equation that uses it.
- Write words inside `\text{}`.
- Keep each equation short and a page's new equations few. A very long equation, or more new equations on one page than the limit, fails without being rendered, and so does every page's maths when MathJax takes too long; the message says which. Split a long equation into steps, or put some equations on another page.
- Inside a sentence, put no space just inside either `$`, and no digit just before the opening `$` or just after the closing one. Otherwise the `$` signs are text, not maths.

A note's sections are written by the writer from a plan, as `write-notes` says, and every sentence the writer writes cites its lines. So for an equation a source gives, copy it as its LaTeX into the brief of the section planned on its line: the writer writes it between single `$` signs inside the sentence that cites that line, and writes no `$$` block, since a block on its own lines cites nothing. To show an equation apart, add its `$$` block with `edit_file` right after the section, once it is written, restating an equation a cited sentence of the section already says.

## Plots

`draw_plot` draws a plot with matplotlib in a sandbox without internet and saves it in the wiki. Give it:

- `path`: where to save it in /wiki/, ending in `.png` for a still plot or `.gif` for a plot that moves.
- `code`: Python that draws it. matplotlib's pyplot is already imported as `plt` and numpy as `np`. For a `.png`, draw one figure: the current figure is saved. For a `.gif`, assign a matplotlib animation, such as a FuncAnimation, to `animation`. A shared style sets the colours, background and size, so set only what the plot needs, such as a title, axis labels and a legend.

When the code fails, the answer names the line and the error. Fix the code and call `draw_plot` again.

## Animations

`animate_maths` draws a short animation from a scene plan with Manim and saves it as a `.gif` or `.mp4`. Use it when a change explains the idea, such as an equation becoming its next step or a point moving along a graph; otherwise prefer an equation or a still plot.

A plan has `objects`, none showing at first, and `steps`, done in order:

- Objects: `text` and `maths` are labels. A `maths` object's `latex` has no `$` signs and must render with MathJax, as a note's equations must. Manim draws it with LaTeX, so use only standard LaTeX maths there, without `\require` or `\ce`. `circle` and `rectangle` are solid shapes when `filled` is true, and a `dot` always is. `arrow`, `line`, `axes` (ticks without numbers) and `graph` (a function of x drawn on axes) are neither. Each has an `id`, and `at`, its centre, or `start` and `end`.
- Steps: `show` and `hide` take `ids`; `move` takes an `id` and where its centre goes, `to`; `transform` morphs `id` into the object `into`, which replaces it; `highlight` briefly enlarges `id` to 1.2 times its size; `wait` holds still. Each lasts `seconds`, 1 by default.

A plan is refused before drawing when a step shows an object that is showing, or acts on one that isn't, or shows a graph before its axes. A scene longer than the limit is refused too, naming the limit. When the sandbox can't draw an object, such as a graph whose expression fails, the answer names the object and the error.

The frame runs from x -7 to 7 and y -4 to 4, with 0, 0 at its centre. Every frame is checked, the frames in the middle of a step too:

- No label may overlap another label or a solid shape.
- Nothing may leave the frame.

Each object is measured as the smallest rectangle around it. When a frame fails, the answer names the step, how far into it, the objects and their rectangles. Change the plan, such as by moving a label, making it smaller with `size`, or hiding a label before another moves onto its place, and call `animate_maths` again. Put a label beside a solid shape, or inside a shape that isn't filled.

## Where to save

Save each plot or animation to a new file. You can draw again over a file you drew earlier in this run, such as to fix it, but a file already in the wiki is refused before anything is drawn: pick another name.

## In the note

Add a plot or animation with `edit_file` right after the section that discusses it, once that section is written, with the line the tool answers, such as `![[maths/parabola.png]]`, and have that section's brief say what it shows. Never say where things sit in it, such as "on the left".

When `draw_plot` and `animate_maths` are missing, no sandbox can draw: write the equations, and say in your answer that no plot or animation could be drawn.
