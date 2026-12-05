import hashlib
import hmac
import os
import uuid
from datetime import datetime, timedelta, timezone
import jwt
from fastapi import Depends, Header, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.config import settings
from app.db import get_db
from app.models import StaffAccount, StaffRole


class StaffActor(BaseModel):
    staff_id: uuid.UUID
    username: str
    role: StaffRole
    clinic_id: str | None = None


def hash_password(password: str, iterations: int = 260_000) -> str:
    salt = os.urandom(16).hex()
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), iterations)
    return f"pbkdf2_sha256${iterations}${salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, iter_str, salt, expected_hex = stored_hash.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        iterations = int(iter_str)
        actual_dk = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt.encode("utf-8"), iterations
        )
        return hmac.compare_digest(actual_dk.hex(), expected_hex)
    except Exception:
        return False


def create_access_token(
    staff_id: uuid.UUID,
    username: str,
    role: StaffRole,
    clinic_id: str | None = None,
    expires_minutes: int = 480,
) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(staff_id),
        "username": username,
        "role": role.value,
        "clinic_id": clinic_id,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=expires_minutes)).timestamp()),
    }
    return jwt.encode(payload, settings.jwt_secret_key, algorithm="HS256")


def decode_access_token(token: str) -> dict:
    try:
        return jwt.decode(token, settings.jwt_secret_key, algorithms=["HS256"])
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


async def get_actor(
    authorization: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> StaffActor:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Bearer authentication token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token = authorization.split(" ", 1)[1].strip()
    data = decode_access_token(token)

    try:
        staff_id = uuid.UUID(str(data["sub"]))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token subject",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    account = (
        await db.execute(select(StaffAccount).where(StaffAccount.id == staff_id))
    ).scalar_one_or_none()

    if account is None or not account.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Staff account does not exist or is inactive",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return StaffActor(
        staff_id=account.id,
        username=account.username,
        role=account.role,
        clinic_id=account.clinic_id,
    )


def require_roles(*allowed_roles: StaffRole):
    async def _guard(actor: StaffActor = Depends(get_actor)) -> StaffActor:
        if actor.role not in allowed_roles and actor.role != StaffRole.ADMIN:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Role {actor.role.value} is not permitted for this action",
            )
        return actor

    return _guard
