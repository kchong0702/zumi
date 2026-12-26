import re

_YES = frozenset(
    {
        "yes", "y", "yep", "yeah", "yup", "yes please", "ok", "okay", "sure",
        "go ahead", "yes go ahead", "ok go ahead", "go for it", "do it",
        "yes do it", "ok do it", "send", "send it", "yes send it", "ok send it",
        "approve", "approved", "allow", "confirm", "confirmed", "proceed",
        "ya", "boleh", "ok boleh", "teruskan", "hantar", "ya hantar",
        "是", "好", "好的", "可以", "行", "发吧", "发送", "確認", "确认", "はい",
        "sí", "si", "oui", "ja", "sim",
    }
)  # fmt: skip
"""The whole messages that say yes to the action the user is shown, in lower case
without punctuation"""


def says_yes(text: str) -> bool:
    """Whether the whole message is a plain yes, by an exact list"""
    if "?" in text or "？" in text:
        return False
    return " ".join(re.sub(r"[^\w\s]", " ", text).split()).casefold() in _YES
