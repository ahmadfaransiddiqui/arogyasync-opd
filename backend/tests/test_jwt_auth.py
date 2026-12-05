from fastapi.testclient import TestClient
from app.main import app


def test_jwt_valid_401_and_403_flows():
    with TestClient(app) as client:
        # 1. Missing auth header -> 401 Unauthorized
        unauth = client.get("/queue/CLINIC-01")
        assert unauth.status_code == 401

        # 2. Malformed Bearer token -> 401 Unauthorized
        bad_bearer = client.get(
            "/queue/CLINIC-01",
            headers={"Authorization": "Bearer invalid.jwt.token"},
        )
        assert bad_bearer.status_code == 401

        # 3. Issue valid RECEPTION token -> can access /queue/CLINIC-01 (200), blocked from /pharmacy/dispense (403)
        rec_tok_res = client.post("/auth/token", json={"role": "RECEPTION"})
        assert rec_tok_res.status_code == 200
        rec_token = rec_tok_res.json()["access_token"]

        queue_ok = client.get(
            "/queue/CLINIC-01",
            headers={"Authorization": f"Bearer {rec_token}"},
        )
        assert queue_ok.status_code == 200

        forbidden_dispense = client.post(
            "/pharmacy/dispense",
            headers={"Authorization": f"Bearer {rec_token}"},
            json={"prescription_item_id": "00000000-0000-0000-0000-000000000000"},
        )
        assert forbidden_dispense.status_code == 403

        # 4. Issue valid PHARMACIST token -> passes role guard (reaches item lookup -> 404 rather than 401/403)
        pharm_tok_res = client.post("/auth/token", json={"role": "PHARMACIST"})
        assert pharm_tok_res.status_code == 200
        pharm_token = pharm_tok_res.json()["access_token"]

        not_found_item = client.post(
            "/pharmacy/dispense",
            headers={"Authorization": f"Bearer {pharm_token}"},
            json={"prescription_item_id": "00000000-0000-0000-0000-000000000000"},
        )
        assert not_found_item.status_code == 404


def test_expired_jwt_returns_401():
    with TestClient(app) as client:
        tok_res = client.post(
            "/auth/token",
            json={"role": "RECEPTION", "expires_minutes": -1},
        )
        assert tok_res.status_code == 200
        expired_token = tok_res.json()["access_token"]

        res = client.get(
            "/queue/CLINIC-01",
            headers={"Authorization": f"Bearer {expired_token}"},
        )
        assert res.status_code == 401
