from typing import Any

from sqlalchemy import ColumnElement, Text, case, func, literal_column, select


def message_text(content: ColumnElement[Any]) -> ColumnElement[str]:
    """The text of a message's content: a string as it is, else its text parts joined"""
    texts = func.jsonb_array_elements_text(
        func.jsonb_path_query_array(
            content, literal_column("""'$[*] ? (@.type == "text").text'::jsonpath""")
        )
    ).table_valued("value")
    return case(
        (
            func.jsonb_typeof(content) == "string",
            content.op("#>>", return_type=Text)(literal_column("'{}'")),
        ),
        else_=select(
            func.coalesce(func.string_agg(texts.c.value, ""), "")
        ).scalar_subquery(),
    )
