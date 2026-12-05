import uuid
from datetime import datetime, timedelta, timezone
import jwt
from fastapi import Depends, Header, HTTPException, status
from pydantic import BaseModel
from app.config import settings
from app.models import StaffRole


class StaffActor(BaseModel):
    staff_id: uuid.UUID
    role: StaffRole


def create_access_token(staff_id: uuid.UUID, role: StaffRole, expires_minutes: int = 480) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(staff_id),
        "role": role.value,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=expires_minutes)).timestamp()),
    }
    return jwt.encode(payload, settings.identity_hash_salt, algorithm="HS256")


def decode_access_token(token: str) -> StaffActor:
    try:
        data = jwt.decode(token, settings.identity_hash_salt, algorithms=["HS256"])
        staff_id = uuid.UUID(str(data["sub"]))
        role = StaffRole(str(data["role"]))
        return StaffActor(staff_id=staff_id, role=role)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


def get_actor(
    authorization: str | None = Header(default=None),
    x_staff_role: StaffRole | None = Header(default=None),
    x_staff_id: str = Header(default="00000000-0000-0000-0000-000000000001"),
) -> StaffActor:
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization.split(" ", 1)[1].strip()
        return decode_access_token(token)

    if x_staff_role is not None:
        try:
            parsed_id = uuid.UUID(x_staff_id)
        except ValueError:
            parsed_id = uuid.UUID("00000000-0000-0000-0000-000000000001")
        return StaffActor(staff_id=parsed_id, role=x_staff_role)

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Missing Bearer token or X-Staff-Role header",
        headers={"WWW-Authenticate": "Bearer"},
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
