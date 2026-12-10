from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import UUID

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError

Role = Literal["admin", "analyst", "customer"]
COOKIE = "basketly_session"
SESSION_AGE = 3600
HASHER = PasswordHasher()
DUMMY_HASH = HASHER.hash("basketly dummy authentication hash")


def verify_password(encoded: str, password: str) -> bool:
    try:
        return HASHER.verify(encoded, password)
    except VerificationError:
        return False


def encode_session(account, secret):
    return jwt.encode(
        {"sub": str(account["id"]), "ver": account["session_version"],
         "exp": datetime.now(timezone.utc) + timedelta(seconds=SESSION_AGE), "iss": "basketly"},
        secret, algorithm="HS256",
    )


def decode_session(token, secret):
    claims = jwt.decode(token, secret, algorithms=["HS256"], issuer="basketly",
                        options={"require": ["sub", "ver", "exp", "iss"]})
    return UUID(claims["sub"]), claims["ver"]
