import time
from typing import Iterable

import jwt
from fastapi import Depends, Header
from pydantic import BaseModel

from app.config import settings
from app.errors import AppError


class Actor(BaseModel):
    id: str
    role: str


def create_token(user_id: str, role: str) -> str:
    now = int(time.time())
    payload = {
        "sub": user_id,
        "role": role,
        "iat": now,
        "exp": now + settings.jwt_expire_minutes * 60,
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_token(token: str) -> Actor:
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
        return Actor(id=payload["sub"], role=payload["role"])
    except jwt.ExpiredSignatureError:
        raise AppError("TOKEN_EXPIRED", "Authentication token has expired", status_code=401)
    except jwt.InvalidTokenError:
        raise AppError("INVALID_TOKEN", "Invalid authentication token", status_code=401)


def get_current_actor(authorization: str | None = Header(default=None)) -> Actor:
    if not authorization or not authorization.startswith("Bearer "):
        raise AppError("UNAUTHORIZED", "Missing or invalid Authorization header", status_code=401)
    token = authorization.split(" ", 1)[1].strip()
    return decode_token(token)


def require_roles(*allowed_roles: str):
    def _checker(actor: Actor = Depends(get_current_actor)) -> Actor:
        if actor.role not in allowed_roles and actor.role != "admin":
            raise AppError(
                "FORBIDDEN",
                f"Role '{actor.role}' is not permitted for this operation",
                status_code=403,
                details={"allowed_roles": list(allowed_roles)},
            )
        return actor

    return _checker
