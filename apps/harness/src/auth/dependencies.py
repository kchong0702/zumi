from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import ValidationError

from src.app.actor import set_actor, user_actor
from src.auth.schemas import User
from src.core.config import AuthSettings

bearer = HTTPBearer()
"""Reads the request's bearer token; 401 without one"""


def _token_user(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer)],
) -> User:
    """The user of the request's bearer access token, checked against the realm's
    signing keys, issuer, audience and lifetime; 401 when it fails any check"""
    settings: AuthSettings = request.app.state.auth
    token = credentials.credentials
    try:
        return User.model_validate(
            jwt.decode(
                token,
                request.app.state.jwks.get_signing_key_from_jwt(token),
                algorithms=list(settings.algorithms),
                audience=settings.audience,
                issuer=settings.issuer,
                leeway=settings.leeway_s,
                options={"require": ["exp", "iss", "aud", "sub", "azp", "typ"]},
            )
        )
    except jwt.PyJWKClientConnectionError as error:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "The realm's signing keys are unreachable",
        ) from error
    except (jwt.PyJWTError, ValidationError) as error:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            f"Invalid token: {error}",
            headers={"WWW-Authenticate": "Bearer"},
        ) from error


async def current_user(
    user: Annotated[User, Depends(_token_user)],
) -> User:
    """The user of the request's token, whom the request writes as"""
    set_actor(user_actor(user.id))
    return user
