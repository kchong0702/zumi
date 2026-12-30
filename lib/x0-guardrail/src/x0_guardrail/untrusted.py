import re


def untrusted(tag: str, text: str, mark: str = "untrusted") -> str:
    """text inside <tag mark>, with any closing tag in it escaped"""
    escaped = re.sub(f"</({tag})", r"&lt;/\1", text, flags=re.IGNORECASE)
    return f"<{tag} {mark}>\n{escaped}\n</{tag}>"
