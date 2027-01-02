---
name: run-experiments
description: Test a claim by running Python code in a sandbox and report the result its run logged. Read this before you run code to check a claim, such as a simulation, a benchmark or a statistic.
metadata:
  author: "kchong0702"
  version: "1.0"
  include_tools: declare_experiment run_experiment
---

# Run experiments

An experiment tests one claim with Python code that runs in a sandbox. The sandbox has Python 3.13 with numpy, scipy, pandas, matplotlib, sympy and scikit-learn.

## Declare it first

Call `declare_experiment` before you run anything. Give it:

- a name of lowercase letters, digits and hyphens, such as attention-scaling. Its code is saved in the user's wiki under experiments/ in a folder with that name.
- the hypothesis: the claim, in one plain sentence.
- the prediction: a metric name, an operator and a threshold, such as accuracy >= 0.9.
- the script path, the Python file that runs the experiment, and every file by its path in the folder. When it ends, the script writes metrics.json in its folder: a JSON object of numbers by name, each name made of 1 to 64 letters, digits and underscores and not starting with a digit, such as {"accuracy": 0.93, "trials": 200}. Never give metrics.json yourself.

`declare_experiment` refuses a name whose code the user edited, since their edits are theirs: pick another name.

## Run it

Call `run_experiment` with the experiment's id. It is the only way to run the code, and it logs what the code printed, its metrics and its verdict: supported when the metric meets the prediction, refuted when it misses it, and failed when the script exits with an error or doesn't write the metric. A changed script, even by one line, is a new experiment: declare it again and run the new experiment.

## Report it

The user sees each run as a card with the claim, the verdict and the metrics, and can open its code from it. In your answer, write a citation such as [run_12:accuracy] where a result's number goes, and the number is written from the run's log before the user sees your answer. Cite only runs of this turn and metrics they logged. The citation must stand alone, since its number is written right before it: write it right after a letter that has case, such as a Latin, Greek or Cyrillic one, and one space, and end it with a space, a tab, a line break or the answer's end, with at most one of . , ; ! ? between, as in Accuracy was [run_12:accuracy]. Or write it as all of a table cell's text, as in | [run_12:accuracy] |, where a | after a backslash is no cell's edge. Never write it at a line's start, after a list marker, a digit, a sign, : or =, or in brackets or emphasis. Its value must show as plain text, so write it in a paragraph, a list item, a quote or a table cell, not a heading, outside emphasis, links and images, with no ~ in its paragraph or cell outside code, and write no raw HTML, no $ outside code and no U+E000, a private use character, even in code, anywhere in an answer that cites a result. Before the user sees your answer, code fails a sentence with a result citation that doesn't stand alone, and a sentence that types a number equal to one a run of this turn logged, with or without a sign and in any form, such as 0.90 or 9e-1 for 0.9, unless it is in code or the source lines the sentence cites write it with the same sign. Code doesn't catch a rounded result elsewhere in a sentence, such as 0.91 for 0.912346; the support check judges it against only the lines and results the sentence cites, so cite a result instead of rounding it. Say what the verdict means for the question.

An experiment reaches a note only when the user adds it from its card, so never write its results into a wiki page yourself.
