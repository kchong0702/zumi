from pathlib import Path

import src.agents

UNMARKED = {
    "ask_about_spec": "the model's own question",
    "animate_maths": "where the app saved the drawing",
    "draw_diagram": "where the app saved the drawing, the drawer's note and the wiki sentences the drawing changed",
    "draw_plot": "where the app saved the drawing",
    "lean": "Lean's output on the model's own proof",
    "quiz": "the model's own quiz and the marking model's reasons",
    "render_diagram": "how the model's own drawing rendered",
    "research_agent": "the research agent's answer",
}
"""The tools whose answers reach the model unmarked, and what they hold"""


def test_each_tool_marks_its_answer_or_says_why_not():
    tools = {
        path.stem: path.read_text()
        for path in Path(src.agents.__path__[0]).glob("*/tools/*.py")
        if "BaseTool" in path.read_text()
    }

    unmarked = {
        name
        for name, code in tools.items()
        if "_TRUST.wrap(" not in code and "numbered_lines(" not in code
    }

    assert unmarked == set(UNMARKED)
