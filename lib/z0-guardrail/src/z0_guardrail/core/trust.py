import re

from pydantic import BaseModel, ConfigDict

from z0_guardrail.core.enums import Origin


class TrustPolicy(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    can_instruct: frozenset[Origin]
    """Whose text the model may take instructions from"""

    def is_untrusted(self, origin: Origin) -> bool:
        """Whether the model must read text of this origin as data"""
        return origin not in self.can_instruct

    def wrap_untrusted(
        self, tag: str, text: str, origin: Origin, mark: str = "untrusted"
    ) -> str:
        """text inside <tag mark>, with any closing tag in it escaped, when its origin is
        untrusted, and as it is otherwise"""
        if not self.is_untrusted(origin):
            return text
        escaped = re.sub(f"</({tag})", r"&lt;/\1", text, flags=re.IGNORECASE)
        return f"<{tag} {mark}>\n{escaped}\n</{tag}>"


AGENT_TRUST = TrustPolicy(can_instruct=frozenset({Origin.APP, Origin.USER}))
"""For an agent the user talks to, which does what they ask"""

HELPER_TRUST = TrustPolicy(can_instruct=frozenset({Origin.APP}))
"""For a model that only judges, labels or rewrites text, the user's included"""
