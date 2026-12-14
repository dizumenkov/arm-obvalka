"""End-to-end GS1 output labeling from the actual GetStages product GTIN."""
from datetime import datetime
from uuid import uuid4

from app import create_app
from test_stage_sync import Remote, FakeStation, PRODUCT_A, product


HEADERS={"X-ARM-Settings":"1"}


def test_gs1_marking_uses_1c_gtin_and_server_production_date(tmp_path):
    app=create_app(instance_path=str(tmp_path))
    app.config["TESTING"]=True
    remote=Remote()
    remote.items[0]["Products"]=[
        product(UID=PRODUCT_A,FullName="Полное имя Лопатки",GTIN="04601234567894")]
    stages=app.extensions["arm_stages"]
    stages.client_factory=remote
    stages.workstation_factory=FakeStation

    with app.test_client() as client:
        settings=client.get("/api/settings").json
        settings["one_c"].pop("password_set")
        settings["one_c"]["base_url"]="https://one-c.invalid/base/hs/arm"
        assert client.put("/api/settings",json=settings,headers=HEADERS).status_code==200
        assert client.post("/api/settings/refresh-stages",json={},headers=HEADERS).json["ok"]
        before=client.get("/api/weighings").json
        stage_id=before["catalog"]["stages"][0]["id"]
        prod=next(p for p in before["catalog"]["products"][stage_id]
                  if p["id"]==PRODUCT_A)
        assert prod["gtin"]=="04601234567894"
        day=before["day"]
        short_date=datetime.strptime(day,"%Y-%m-%d").strftime("%y%m%d")

        uid=str(uuid4())
        payload=dict(id=uid,kind="out",stage=stage_id,item=PRODUCT_A,
                     name=prod["name"],party="Browser's old default",
                     scale="s2",weight_kg="12.345",places=None,parts=[],day=day)
        saved=client.post("/api/weighings",json=payload,headers=HEADERS)
        assert saved.status_code==201,saved.get_data(as_text=True)
        record=saved.json["record"]
        expected_batch="(01)04601234567894(11)"+short_date
        assert record["party"]==expected_batch
        assert record["barcode"]==expected_batch+"(3103)012345"
        assert record["barcodeData"]=="010460123456789411"+short_date+"3103012345"
        assert client.post("/api/weighings",json=payload,headers=HEADERS).json["record"]==record
        journal=client.get("/api/weighings").json["records"]
        assert journal[0]["id"]==uid
        assert journal[0]["party"]==record["party"]
        assert journal[0]["barcode"]==record["barcode"]
        # The external record stays immutable when GetStages later changes GTIN.
        remote.items[0]["Products"]=[
            product(UID=PRODUCT_A,FullName="Новое полное имя",GTIN="00000000000000")]
        assert client.post("/api/settings/refresh-stages",json={},headers=HEADERS).json["ok"]
        again=client.get("/api/weighings").json["records"][0]
        assert again["party"]==expected_batch
        assert again["barcode"]==record["barcode"]
