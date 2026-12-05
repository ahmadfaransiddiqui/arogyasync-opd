import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete

from app.auth import hash_password
from app.db import AsyncSessionLocal, engine
from app.main import app
from app.models import Base, StaffAccount, StaffRole

TEST_USERNAMES = ["admin_test", "reception_test", "nurse_v2"]


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def auth_client():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with AsyncSessionLocal() as session:
        await session.execute(delete(StaffAccount).where(StaffAccount.username.in_(TEST_USERNAMES)))
        session.add_all(
            [
                StaffAccount(
                    username="admin_test",
                    full_name="Test Admin",
                    password_hash=hash_password("AdminPass@2026!"),
                    role=StaffRole.ADMIN,
                    clinic_id="CLINIC-01",
                    is_active=True,
                ),
                StaffAccount(
                    username="reception_test",
                    full_name="Test Receptionist",
                    password_hash=hash_password("RecepPass@2026!"),
                    role=StaffRole.RECEPTION,
                    clinic_id="CLINIC-01",
                    is_active=True,
                ),
            ]
        )
        await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client

    async with AsyncSessionLocal() as session:
        await session.execute(delete(StaffAccount).where(StaffAccount.username.in_(TEST_USERNAMES)))
        await session.commit()


@pytest.mark.anyio
async def test_login_and_staff_lifecycle_and_deactivation(auth_client: AsyncClient):
    # 1. Invalid credentials rejected
    bad_login = await auth_client.post(
        "/auth/login",
        json={"username": "admin_test", "password": "WrongPassword!"},
    )
    assert bad_login.status_code in (401, 403)

    # 2. Valid admin login returns access_token
    admin_login = await auth_client.post(
        "/auth/login",
        json={"username": "admin_test", "password": "AdminPass@2026!"},
    )
    assert admin_login.status_code == 200
    admin_token = admin_login.json()["access_token"]
    assert admin_token

    # 3. Unauthenticated and non-admin staff creation rejected
    unauth_create = await auth_client.post(
        "/auth/staff",
        json={
            "username": "nurse_v2",
            "full_name": "V2 Triage Nurse",
            "role": "NURSE",
            "clinic_id": "CLINIC-01",
            "password": "NursePass@2026!",
        },
    )
    assert unauth_create.status_code in (401, 403)

    rec_login = await auth_client.post(
        "/auth/login",
        json={"username": "reception_test", "password": "RecepPass@2026!"},
    )
    assert rec_login.status_code == 200
    rec_token = rec_login.json()["access_token"]

    non_admin_create = await auth_client.post(
        "/auth/staff",
        headers={"Authorization": f"Bearer {rec_token}"},
        json={
            "username": "nurse_v2",
            "full_name": "V2 Triage Nurse",
            "role": "NURSE",
            "clinic_id": "CLINIC-01",
            "password": "NursePass@2026!",
        },
    )
    assert non_admin_create.status_code == 403

    # 4. Admin creates new NURSE account and duplicate username returns 409
    created = await auth_client.post(
        "/auth/staff",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={
            "username": "nurse_v2",
            "full_name": "V2 Triage Nurse",
            "role": "NURSE",
            "clinic_id": "CLINIC-01",
            "password": "NursePass@2026!",
        },
    )
    assert created.status_code == 201
    assert created.json()["username"] == "nurse_v2"
    assert created.json()["is_active"] is True

    dup = await auth_client.post(
        "/auth/staff",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={
            "username": "nurse_v2",
            "full_name": "V2 Triage Nurse",
            "role": "NURSE",
            "clinic_id": "CLINIC-01",
            "password": "NursePass@2026!",
        },
    )
    assert dup.status_code == 409

    # 5. Active nurse can sign in
    nurse_login_before = await auth_client.post(
        "/auth/login",
        json={"username": "nurse_v2", "password": "NursePass@2026!"},
    )
    assert nurse_login_before.status_code == 200

    # 6. Admin cannot deactivate self
    self_deact = await auth_client.patch(
        "/auth/staff",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"username": "admin_test", "is_active": False},
    )
    assert self_deact.status_code == 400

    # 7. Admin deactivates nurse_v2 via PATCH /auth/staff -> login is rejected
    deactivated = await auth_client.patch(
        "/auth/staff",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"username": "nurse_v2", "is_active": False},
    )
    assert deactivated.status_code == 200
    assert deactivated.json()["is_active"] is False

    nurse_login_after = await auth_client.post(
        "/auth/login",
        json={"username": "nurse_v2", "password": "NursePass@2026!"},
    )
    assert nurse_login_after.status_code in (401, 403)
    assert "access_token" not in nurse_login_after.json()
