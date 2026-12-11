"""HTTP integration for the GetMaterials refresh button and local security guard."""
from datetime import datetime, timezone

from app import create_app
from test_materials_sync import MaterialsRemote, LOT_A, RAW_A, stock, lot
from test_stage_sync import A, FakeStation, Remote, material, stage, clock


HEADERS = {"X-ARM-Settings": "1"}


def test_manual_materials_refresh_updates_visible_stock_and_zeros_missing(tmp_path):
    app = create_app(instance_path=str(tmp_path))
    app.config["TESTING"] = True
    c = clock()
    c.now = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
    stages = app.extensions["arm_stages"]
    materials = app.extensions["arm_materials"]
    stages.clock = materials.clock = c
    stage_remote = Remote()
    stage_remote.items = [stage(
        UID=A, Name="Обвалка", Daily=True, Position=1, Active=True,
        Materials=[material(UID=RAW_A)], Products=[])]
    stages.client_factory = stage_remote
    stages.workstation_factory = FakeStation
    remote = MaterialsRemote()
    remote.stage_data[A] = {"Items": [stock(RAW_A, lot(weight="27.5", description="Смена 1\\nКонтроль качества"))]}
    materials.client_factory = remote
    materials.workstation_factory = FakeStation

    with app.test_client() as client:
        settings = client.get("/api/settings").json
        settings["one_c"].pop("password_set")
        settings["one_c"]["base_url"] = "https://one-c.invalid/base/hs/arm"
        assert client.put("/api/settings", json=settings, headers=HEADERS).status_code == 200
        # Protect stage/material separation: materials cannot silently call GetStages.
        before = client.post("/api/settings/refresh-materials", json={}, headers=HEADERS)
        assert before.status_code == 200 and before.json["code"] == "identity_not_bound"
        assert client.post("/api/settings/refresh-stages", json={}, headers=HEADERS).json["ok"]

        result = client.post("/api/settings/refresh-materials", json={}, headers=HEADERS)
        assert result.status_code == 200 and result.json["ok"] is True
        visible = client.get("/api/weighings").json["catalog"]["stock"]
        assert any(row["balance"] == "27.5" and row["name"] == "Полутуша говяжья"
                   and row["partyDescription"] == "Смена 1\\nКонтроль качества"
                   for row in visible)

        remote.stage_data[A] = {"Items": []}
        assert client.post("/api/settings/refresh-materials", json={}, headers=HEADERS).json["ok"]
        visible = client.get("/api/weighings").json["catalog"]["stock"]
        assert any(row["balance"] == "0" and row["name"] == "Полутуша говяжья"
                   for row in visible)


def test_materials_refresh_rejects_nonlocal_requests_and_ambiguous_payload(tmp_path):
    app = create_app(instance_path=str(tmp_path))
    app.config["TESTING"] = True
    with app.test_client() as client:
        assert client.post("/api/settings/refresh-materials", json={}).status_code == 403
        assert client.post("/api/settings/refresh-materials", json={}, headers=HEADERS,
                           environ_overrides={"REMOTE_ADDR": "192.0.2.1"}).status_code == 403
        assert client.post("/api/settings/refresh-materials", json={"StageUID": A},
                           headers=HEADERS).status_code == 400
        assert client.post("/api/settings/refresh-materials", data="{}", headers=HEADERS,
                           content_type="text/plain").status_code == 415
        result = client.post("/api/settings/refresh-materials", json={}, headers=HEADERS)
        assert result.status_code == 200 and result.json["code"] == "not_configured"
