from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class User(BaseModel):
    model_config = ConfigDict(
        extra="ignore", frozen=True, use_attribute_docstrings=True
    )

    id: UUID = Field(alias="sub")
    """The user the token speaks for, its sub claim"""

    client_id: str = Field(alias="azp")
    """The client calling the harness, its azp claim, such as zumi-channel"""

    token_type: Literal["Bearer"] = Field(alias="typ")
    """The token's typ claim, Bearer on a Keycloak access token and ID on an ID
    token, which is refused"""

    scope: str = ""
    """The scopes the token grants, space-separated, its scope claim"""
