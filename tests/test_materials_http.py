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
    remote.stage_data[A] = {"Items": [stock(RAW_A, lot(weight="27.5", description="Смена 1\nКонтроль качества"))]}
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
                   and row["partyDescription"] == "Смена 1\nКонтроль качества"
                   for row in visible)

        remote.stage_data[A] = {"Items": []}
        assert client.post("/api/settings/refresh-materials", json={}, headers=HEADERS).json["ok"]
        visible = client.get("/api/weighings").json["catalog"]["stock"]
        assert not any(row["name"] == "Полутуша говяжья" and row["stage"] == A
                       for row in visible), "absent batch is no longer available"
        import sqlite3
        with sqlite3.connect(tmp_path / "arm_outbox.sqlite3") as db:
            assert db.execute("SELECT weight_nkg FROM arm_batch_stock_v1 WHERE batch_id=?",
                              (LOT_A,)).fetchone()[0] == 0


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



def test_save_raw_weighing_after_live_1c_materials_snapshot(tmp_path):
    """Regression: a 1C-batched raw weighing must persist and appear immediately."""
    from uuid import uuid4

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
    remote.stage_data[A] = {"Items": [stock(RAW_A, lot(weight="27.5"))]}
    materials.client_factory = remote
    materials.workstation_factory = FakeStation

    with app.test_client() as client:
        settings = client.get("/api/settings").json
        settings["one_c"].pop("password_set")
        settings["one_c"]["base_url"] = "https://one-c.invalid/base/hs/arm"
        assert client.put("/api/settings", json=settings, headers=HEADERS).status_code == 200
        assert client.post("/api/settings/refresh-stages", json={}, headers=HEADERS).json["ok"]
        assert client.post("/api/settings/refresh-materials", json={}, headers=HEADERS).json["ok"]
        before = client.get("/api/weighings").json
        row = next(s for s in before["catalog"]["stock"] if s["stage"] == A and s["name"] == "Полутуша говяжья" and float(s["balance"]) > 0)
        uid = str(uuid4())
        payload = dict(id=uid, kind="in", stage=A, item=row["party"],
                       name=row["name"], party=row["party"], scale="s1",
                       weight_kg="12.5", places=1, parts=[], day=before["day"])
        response = client.post("/api/weighings", json=payload, headers=HEADERS)
        assert response.status_code == 201, response.get_data(as_text=True)
        assert response.json["id"] == uid
        assert response.json["record"]["weight_kg"] == "12.5"
        # The stored weighing must reference GetMaterials' real UID, not
        # a synthetic batch ID created from its visible Name.
        import sqlite3
        with sqlite3.connect(tmp_path / "arm_outbox.sqlite3") as db:
            assert db.execute("SELECT batch_id FROM weighings WHERE id=?", (uid,)).fetchone()[0] == LOT_A
        after = client.get("/api/weighings").json
        assert any(rec["id"] == uid for rec in after["records"])
        assert client.post("/api/weighings", json=payload, headers=HEADERS).json["replayed"]


def test_same_name_distinct_material_uids_can_be_weighed_without_mixing_batches(tmp_path):
    """Two 1C materials may share Name. The operator's UID selects the exact one."""
    from uuid import uuid4
    import sqlite3

    app = create_app(instance_path=str(tmp_path))
    app.config["TESTING"] = True
    c = clock()
    c.now = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
    stages, materials = app.extensions["arm_stages"], app.extensions["arm_materials"]
    stages.clock = materials.clock = c
    stage_remote = Remote()
    stage_remote.items = [stage(
        UID=A, Name="Этап", Daily=True, Position=1, Active=True,
        Materials=[material(UID=RAW_A),material(UID="e19f04f4-48f8-493d-9b88-cb5fd01c8478")],
        Products=[])]
    stages.client_factory = stage_remote
    stages.workstation_factory = FakeStation
    remote = MaterialsRemote()
    other_uid = "e19f04f4-48f8-493d-9b88-cb5fd01c8478"
    other_batch = "730ed072-9710-4ab9-8cd8-31b9cb45c90c"
    remote.stage_data[A] = {"Items": [
        stock(RAW_A,lot(LOT_A,"Первая",weight="80")),
        stock(other_uid,lot(other_batch,"Вторая",weight="50")),
    ]}
    materials.client_factory = remote
    materials.workstation_factory = FakeStation

    with app.test_client() as client:
        settings = client.get("/api/settings").json
        settings["one_c"].pop("password_set")
        settings["one_c"]["base_url"] = "https://one-c.invalid/base/hs/arm"
        assert client.put("/api/settings", json=settings, headers=HEADERS).status_code == 200
        assert client.post("/api/settings/refresh-stages", json={}, headers=HEADERS).json["ok"]
        assert client.post("/api/settings/refresh-materials", json={}, headers=HEADERS).json["ok"]
        initial = client.get("/api/weighings").json
        raw = [r for r in initial["catalog"]["stock"] if r["stage"]==A
               and r["name"]=="Полутуша говяжья"]
        assert len(raw) == 2 and {r["materialUID"] for r in raw} == {RAW_A,other_uid}

        def weighing(row,weight):
            return dict(id=str(uuid4()),kind="in",stage=A,item=row["party"],
                        name=row["name"],party=row["party"],scale="s1",
                        weight_kg=str(weight),places=1,parts=[],day=initial["day"],
                        materialUID=row["materialUID"],batchUID=row["batchUID"])
        one=next(x for x in raw if x["materialUID"] == RAW_A)
        two=next(x for x in raw if x["materialUID"] == other_uid)
        first=weighing(one,"12.5")
        created=client.post("/api/weighings",json=first,headers=HEADERS)
        assert created.status_code == 201,created.get_data(as_text=True)
        assert client.post("/api/weighings",json=first,headers=HEADERS).json["replayed"]
        second=weighing(two,"8.25")
        created=client.post("/api/weighings",json=second,headers=HEADERS)
        assert created.status_code == 201,created.get_data(as_text=True)
        after=client.get("/api/weighings").json
        assert len([r for r in after["records"] if r["stage"]==A])==2
        with sqlite3.connect(tmp_path/"arm_outbox.sqlite3") as db:
            assert db.execute("SELECT nomenclature_id,batch_id FROM weighings WHERE id=?",
                              (first["id"],)).fetchone() == (RAW_A,LOT_A)
            assert db.execute("SELECT nomenclature_id,batch_id FROM weighings WHERE id=?",
                              (second["id"],)).fetchone() == (other_uid,other_batch)
        invalid=weighing(one,"1")
        invalid["batchUID"]=other_batch
        bad=client.post("/api/weighings",json=invalid,headers=HEADERS)
        assert bad.status_code == 409, bad.get_data(as_text=True)
        assert all(r["id"]!=invalid["id"] for r in client.get("/api/weighings").json["records"])
