from langchain_core.tools import BaseTool, StructuredTool
from pydantic import ConfigDict, Field, create_model


def _ask_about_spec(item: str, question: str, options: list[str]) -> str:
    """Asks about one item of the spec instead of drawing, and ends the drawing"""
    return f"About {item}: {question} Options: {'; '.join(options) or 'none'}."


def ask_about_spec_tool() -> BaseTool:
    """ask_about_spec, which ends the diagrammer's run with a question about one spec
    item"""
    return StructuredTool.from_function(
        func=_ask_about_spec,
        name="ask_about_spec",
        args_schema=create_model(
            "AskAboutSpecArgs",
            __config__=ConfigDict(extra="forbid"),
            item=(str, Field(description="The id of the box or arrow you ask about")),
            question=(str, Field(description="What is unclear about it")),
            options=(
                list[str],
                Field(description="The readings you see, one per option"),
            ),
        ),
        return_direct=True,
    )
