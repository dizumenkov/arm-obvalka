import json
from base64 import b64decode
from copy import deepcopy

import pytest
import requests

from arm_one_c import (OneCClient, OneCError, decode_response, build_envelope,
                       REQUEST_TYPES, MAX_RESPONSE_BYTES)

RID = "c65a127a-007e-4ad5-ad7b-1d6f276084e7"
CFG = {"base_url":"https://test.invalid/unf/hs/arm","username":"api","password":"secret",
       "user_code":"000123","timeout":5}
OP = {"DatabaseUID":"db-uuid","WorkstationUID":"station-uuid","OperationUID":RID,
      "EntityUID":"weighing-uuid","Action":"create","Payload":{}}
STATUS = {"DatabaseUID":"88cbf629-5727-513c-bd1f-209ff4500a9c",
          "WorkstationUID":"1c2c50a3-ea0a-404f-b32d-8d5b617545bf",
          "OperationUID":RID,"EntityUID":"f120b274-36d4-4a80-9833-cf108abc8912"}


def env(result="OK", request_id=RID, data=None):
    return {"Result":result,"Request_ID":request_id,"Data":{} if data is None else data,"Description":"Описание"}


def decode(body=None,status=200,ct="application/json; charset=utf-8",rid=RID):
    raw=json.dumps(env() if body is None else body,ensure_ascii=False).encode()
    return decode_response(status,ct,raw,rid)


class Response:
    def __init__(self,body,ct="application/json; charset=utf-8",status=200):
        self.body=body;self.status_code=status;self.headers={"Content-Type":ct}
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def iter_content(self,chunk_size):
        for i in range(0,len(self.body),chunk_size):yield self.body[i:i+chunk_size]


class Session:
    def __init__(self,reply=None):
        self.trust_env=True;self.calls=[];self.reply=reply
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def post(self,url,**options):
        self.calls.append((url,options))
        if isinstance(self.reply,Exception):raise self.reply
        if self.reply is not None:return self.reply
        envelope=json.loads(options["data"])
        response_data = {"Items": []} if envelope["Type"] == "GetStages" else {}
        return Response(json.dumps(env(request_id=envelope["Request_ID"], data=response_data)).encode())


@pytest.mark.parametrize("type_",sorted(REQUEST_TYPES))
def test_all_calls_use_single_post_and_exact_envelope(type_):
    session=Session();client=OneCClient(CFG,session_factory=lambda:session)
    data=(OP if type_=="ApplyOperation" else
          {"DatabaseUID":"db-id","WorkstationUID":"station-id","Date":"2026-12-10"}
          if type_=="GetStages" else STATUS if type_=="GetOperationStatus" else {"Field":"значение"})
    response=client.call(type_,data,request_id=RID)
    url,opts=session.calls[0]
    assert url=="https://test.invalid/unf/hs/arm/work/obvalka"
    envelope=json.loads(opts["data"])
    assert envelope=={"Type":type_,"User":"000123","Request_ID":RID,"Data":data}
    assert not opts["allow_redirects"] and opts["verify"] is True
    assert opts["auth"] is None and session.auth is None and not session.trust_env
    assert b64decode(opts["headers"]["Authorization"][6:]) == b"api:secret"
    assert opts["headers"]["Content-Type"]=="application/json; charset=utf-8"
    assert response.request_id==RID


@pytest.mark.parametrize("ct,kind,body",[
 ("text/plain; charset=utf-8","text","Простой ответ"),
 ("TEXT/HTML; CHARSET=\"UTF-8\"","html","<h1>Страница</h1>"),
 ("application/xml","xml","<?xml version='1.0'?><value>7</value>"),
])
def test_non_json_dispatched_by_content_type(ct,kind,body):
    r=decode_response(200,ct,body.encode(),RID)
    assert r.kind==kind and r.body==body
    assert not r.acknowledges_operation(OP)


def test_json_charset_parameter_order_and_bom():
    r=decode_response(200,'Application/JSON; profile=v2; charset=UTF-8',
                      b'\xef\xbb\xbf'+json.dumps(env()).encode(),RID)
    assert r.result=="OK"


@pytest.mark.parametrize("body",[
 {"Result":"ok","Request_ID":RID,"Data":{},"Description":""},
 {"Result":["OK"],"Request_ID":RID,"Data":{},"Description":""},
 {"Result":"OK","Request_ID":RID,"Data":{}},
 {"Result":"OK","Request_ID":"other","Data":{},"Description":""},
 ["OK"], None,
])
def test_bad_json_envelope(body):
    # None here means actual JSON null.
    with pytest.raises(OneCError):
        decode_response(200,"application/json",json.dumps(body).encode(),RID)


@pytest.mark.parametrize("raw",[b'{"Result":"OK","Result":"ERROR"}',b'{"Result":NaN}',b'not JSON'])
def test_reject_duplicate_invalid_and_nonfinite_json(raw):
    with pytest.raises(OneCError):decode_response(200,"application/json",raw,RID)


@pytest.mark.parametrize("ct",["", "application/octet-stream", "application/json; charset=windows-1251"])
def test_unsupported_content_type(ct):
    with pytest.raises(OneCError):decode_response(200,ct,b"{}",RID)


def test_error_and_wait_never_acknowledge():
    data=dict(OP,OperationStatus="applied",AppliedAt="2026-12-08T10:30:00Z")
    assert not decode(env("WAIT",data=data),202).acknowledges_operation(OP)
    assert not decode(env("ERROR",data=data),200).acknowledges_operation(OP)
    assert not decode(env("OK",data=data),500).acknowledges_operation(OP)


def test_receipt_checks_exact_operation_and_aware_timestamp():
    data={k:v for k,v in OP.items() if k!="Payload"}
    data.update(OperationStatus="applied",AppliedAt="2026-12-08T10:30:00Z")
    assert decode(env(data=data),201).acknowledges_operation(OP)
    assert not decode(env(data=dict(data,EntityUID="other"))).acknowledges_operation(OP)
    assert not decode(env(data=dict(data,AppliedAt="2026-12-08T10:30:00"))).acknowledges_operation(OP)
    assert not decode(env(data=dict(data,OperationStatus="not_found"))).acknowledges_operation(OP)


def test_replay_preserves_request_and_body():
    session=Session();client=OneCClient(CFG,session_factory=lambda:session)
    client.call("ApplyOperation",OP,request_id=RID)
    client.call("ApplyOperation",OP,request_id=RID)
    assert session.calls[0][1]["data"]==session.calls[1][1]["data"]


def test_mutation_requires_id_and_bound_database():
    with pytest.raises(OneCError):build_envelope("ApplyOperation",OP)
    with pytest.raises(OneCError):build_envelope("ApplyOperation",OP,request_id="wrong")
    with pytest.raises(OneCError):build_envelope("ApplyOperation",dict(OP,DatabaseUID="local:unbound"),request_id=RID)
    with pytest.raises(OneCError):build_envelope("ApplyOperation",dict(OP,Payload={"ReferenceOrigin":"local_catalog"}),request_id=RID)


@pytest.mark.parametrize("base",[
 "https://api:secret@test.invalid/unf/hs/arm", "https://test.invalid/unf/hs/arm/v1",
 "https://test.invalid/unf/hs/arm/work/obvalka", "file:///tmp/hs/arm",
 "https://test.invalid/unf/hs/arm?x=1", "https://test.invalid/a/../hs/arm",
])
def test_invalid_root_fails_without_http(base):
    session=Session()
    with pytest.raises(OneCError):OneCClient(dict(CFG,base_url=base),session_factory=lambda:session)
    assert not session.calls


def test_no_redirect_or_automatic_retry():
    session=Session(Response(b"",ct="text/plain",status=307))
    with pytest.raises(OneCError) as exc:
        OneCClient(CFG,session_factory=lambda:session).call("ApplyOperation",OP,request_id=RID)
    assert exc.value.code=="redirect" and exc.value.ambiguous
    assert len(session.calls)==1


def test_timeout_mutation_is_unknown_and_secrets_not_exposed():
    session=Session(requests.Timeout("secret and https://api:secret@private"))
    with pytest.raises(OneCError) as exc:
        OneCClient(CFG,session_factory=lambda:session).call("ApplyOperation",OP,request_id=RID)
    assert exc.value.ambiguous and "secret" not in str(exc.value)
    assert len(session.calls)==1


def test_response_limits_and_utf8():
    with pytest.raises(OneCError):decode_response(200,"text/plain",b"x"*(MAX_RESPONSE_BYTES+1),RID)
    with pytest.raises(OneCError):decode_response(200,"text/plain",b"\xff",RID)


def test_probe_reports_wait_ready_false_and_can_show_html():
    request_id=[]
    class EchoSession(Session):
        def post(self,url,**kw):
            self.calls.append((url,kw));rid=json.loads(kw["data"])["Request_ID"];request_id.append(rid)
            return Response(json.dumps(env("WAIT",rid,{"RetryAfterSeconds":3})).encode(),status=202)
    s=EchoSession();r=OneCClient(CFG,session_factory=lambda:s).probe()
    assert not r["ok"] and not r["ready"] and r["response"]["body"]["Result"]=="WAIT"
    s=Session(Response(b"<h1>Info</h1>",ct="text/html; charset=utf-8"))
    r=OneCClient(CFG,session_factory=lambda:s).probe()
    assert r["ok"] and not r["ready"] and r["response"]["kind"]=="html"


@pytest.mark.parametrize("request_id",["", "bad\r\nX: y", "русский", "a"*129])
def test_request_id_safe_for_correlation_headers(request_id):
    with pytest.raises(OneCError):
        build_envelope("Ping",{},request_id=request_id)


def test_bad_type_rejected_before_http():
    with pytest.raises(OneCError):
        build_envelope(["Ping"],{})


def test_non_utf8_serializable_input_not_sent():
    session=Session()
    with pytest.raises(OneCError):
        OneCClient(CFG,session_factory=lambda:session).call("Ping",{"X":"\ud800"})
    assert not session.calls


def test_removed_get_nomenclature_is_not_a_supported_request():
    assert "GetNomenclature" not in REQUEST_TYPES
    with pytest.raises(OneCError):
        build_envelope("GetNomenclature", {})


@pytest.mark.parametrize("type_,data", [
    ("Ping", {"ready":False}),
    ("Ping", {"Ready":True,"DatabaseId":"invalid"}),
    ("Ping", {"Ready":True,"DatabaseUid":"invalid"}),
    ("Ping", {"Ready":True,"DatabaseID":"invalid"}),
    ("GetIdentity", {"workstation_id":"old"}),
    ("GetStages", {"Items":[{"UID":"good","PartOptions":[{"id":"old"}]}]}),
    ("ApplyOperation",dict(OP,Payload={"ReferenceOrigin":"synced","Batch":{"batch_id":"old"}})),
])
def test_1c_data_rejects_legacy_names_in_nested_request(type_,data):
    with pytest.raises(OneCError) as exc:
        build_envelope(type_,data,request_id=RID)
    assert exc.value.code=="data_fields"


@pytest.mark.parametrize("data",[
    {"Ready":False,"other_value":0},
    {"Items":[{"UID":"valid","PartOptions":[{"id":"legacy","Name":"Часть","Priority":1}]}]},
])
def test_1c_response_rejects_legacy_names_at_every_depth(data):
    with pytest.raises(OneCError) as exc:
        decode(env(data=data))
    assert exc.value.code=="data_fields"


def test_1c_request_and_response_validate_get_stages_data():
    request_data={"DatabaseUID":"db-id","WorkstationUID":"station-id",
                  "Date":"2026-12-10"}
    request=build_envelope("GetStages",request_data,request_id=RID)
    assert request["Data"]==request_data
    response=decode_response(200, "application/json", json.dumps(env(data={"Items":[{
        "UID":"stage-id","Name":"Обвалка","Daily":True,"Position":1,
        "Active":True,"Materials":[],"Products":[]}]})).encode(), RID, type_="GetStages")
    assert response.result=="OK"

def test_probe_reads_only_pascal_ready():
    class ProbeSession(Session):
        def post(self,url,**options):
            rid=json.loads(options["data"])["Request_ID"]
            return Response(json.dumps(env(request_id=rid,data={"Ready":True})).encode())
    assert OneCClient(CFG,session_factory=ProbeSession).probe()["ready"] is True


@pytest.mark.parametrize("data", [
    {"Items": [{"UID": "x", "Name": "x", "priority": 1}]},
    {"items": []},
    {"items": [], "Items": []},
    {"Items": "not-a-list"},
])
def test_get_stages_response_rejects_wrong_names_and_shapes(data):
    raw = json.dumps(env(data=data)).encode("utf-8")
    with pytest.raises(OneCError) as exc:
        decode_response(200, "application/json", raw, RID, type_="GetStages")
    assert exc.value.code == "data_fields"


def test_get_stages_uses_exact_wire_envelope_over_http():
    payload = {"Items": [{
        "UID": "c38f617c-3e35-4326-bfc5-0bd44f37b104",
        "Name": "Обвалка", "Daily": True, "Position": 1,
        "Active": True,
        "Materials": [{"UID": "4a1ea061-432c-4088-a0c2-e1b622cb51aa",
                       "Name": "Полутуша", "PartOptions": [
                           {"UID": "part-1", "Name": "Перед", "Priority": 1}]}],
        "Products": []}]}
    class StagesSession(Session):
        def post(self, url, **options):
            self.calls.append((url, options))
            wire = json.loads(options["data"])
            assert wire["Type"] == "GetStages"
            assert wire["Data"] == {
                "DatabaseUID": "88cbf629-5727-413c-bd1f-209ff4500a9c",
                "WorkstationUID": "997af637-c3b6-42ed-8dc1-37c76e0312fb",
                "Date": "2026-12-10"}
            return Response(json.dumps(env(request_id=wire["Request_ID"], data=payload)).encode())
    session = StagesSession()
    result = OneCClient(CFG, session_factory=lambda:session).call(
        "GetStages", {
            "DatabaseUID": "88cbf629-5727-413c-bd1f-209ff4500a9c",
            "WorkstationUID": "997af637-c3b6-42ed-8dc1-37c76e0312fb",
            "Date": "2026-12-10"}, request_id=RID)
    assert result.body["Data"] == payload


def test_get_stages_legacy_snake_case_rejected_before_network():
    with pytest.raises(OneCError) as exc:
        build_envelope("GetStages", {"database_id": "db",
                                     "workstation_id": "ws", "date": "2026-12-10"})
    assert exc.value.code == "data_fields"
    with pytest.raises(OneCError) as exc:
        build_envelope("GetStages", {"DatabaseUID": "db", "WorkstationUID": "ws",
                                     "Date": "2026-12-10", "Cursor": "extra"})
    assert exc.value.code == "data_fields"
    with pytest.raises(OneCError):
        build_envelope("Ping", {"database_id": "db"})


def test_get_stages_matches_requested_pascalcase_envelope():
    data = {
        "DatabaseUID": "88cbf629-5727-513c-bd1f-209ff4500a9c",
        "WorkstationUID": "1c2c50a3-ea0a-404f-b32d-8d5b617545bf",
        "Date": "2026-12-10",
    }
    request = build_envelope(
        "GetStages", data, user="",
        request_id="4898e29a-943b-4d31-b248-8854507a8f5b",
    )
    assert request == {
        "Type": "GetStages",
        "User": "",
        "Request_ID": "4898e29a-943b-4d31-b248-8854507a8f5b",
        "Data": data,
    }

@pytest.mark.parametrize("obsolete_type", ["GetWarehouses", "GetWarehouseCells"])
def test_warehouse_cell_requests_are_not_supported(obsolete_type):
    assert obsolete_type not in REQUEST_TYPES
    with pytest.raises(OneCError, match="Неизвестный Type"):
        build_envelope(obsolete_type, {}, request_id=RID)


@pytest.mark.parametrize("field", sorted(STATUS))
def test_status_requires_each_identifier(field):
    session = Session()
    client = OneCClient(CFG, session_factory=lambda:session)
    data = dict(STATUS)
    del data[field]
    with pytest.raises(OneCError) as exc:
        client.call("GetOperationStatus", data)
    assert exc.value.code == "data_fields"
    assert not session.calls


@pytest.mark.parametrize("value", [None, 123, "", "local:unbound", "not-a-uuid",
                                   "00000000-0000-0000-0000-000000000000",
                                   "f120b27436d44a809833cf108abc8912"])
def test_status_rejects_invalid_entity_uid(value):
    with pytest.raises(OneCError) as exc:
        build_envelope("GetOperationStatus", dict(STATUS, EntityUID=value))
    assert exc.value.code == "data_fields"


def test_status_rejects_extra_fields():
    with pytest.raises(OneCError) as exc:
        build_envelope("GetOperationStatus", dict(STATUS, Action="delete"))
    assert exc.value.code == "data_fields"


@pytest.mark.parametrize("action", ["create", "delete"])
def test_status_preserves_original_operation_and_entity_uid(action):
    data = dict(STATUS)
    if action == "create":
        data["EntityUID"] = data["OperationUID"]
    envelope = build_envelope("GetOperationStatus", data)
    assert envelope["Data"] == data
    assert envelope["Request_ID"] != data["OperationUID"]
    original = dict(data, Action=action, Payload={})
    receipt = dict(data, Action=action, OperationStatus="applied",
                   AppliedAt="2026-12-15T10:30:00Z")
    response = decode(env(request_id=envelope["Request_ID"], data=receipt),
                      rid=envelope["Request_ID"])
    assert response.acknowledges_operation(original)
    wrong = dict(receipt, EntityUID="f320b274-36d4-4a80-9833-cf108abc8914")
    response = decode(env(request_id=envelope["Request_ID"], data=wrong),
                      rid=envelope["Request_ID"])
    assert not response.acknowledges_operation(original)


@pytest.mark.parametrize("action", ["create", "delete"])
def test_receipt_local_database_time(action):
    original = dict(OP, Action=action)
    data = {k:v for k,v in original.items() if k != "Payload"}
    data.update(OperationStatus="applied", AppliedAt="2026-12-17T14:17:57")
    response = decode(env(data=data))
    assert response.acknowledges_operation(original, database_timezone="Asia/Yekaterinburg")
    assert response.receipt_error(original) == "AppliedAt_timezone_missing"
    assert response.receipt_error(original, database_timezone="invalid/zone") == "invalid_database_timezone"
    for key in ("DatabaseUID", "WorkstationUID", "OperationUID", "EntityUID", "Action"):
        wrong = decode(env(data=dict(data, **{key:"other"})))
        assert wrong.receipt_error(original, database_timezone="Asia/Yekaterinburg") == key+"_mismatch"
    invalid = decode(env(data=dict(data, AppliedAt="invalid")))
    assert invalid.receipt_error(original, database_timezone="Asia/Yekaterinburg") == "invalid_AppliedAt"
    explicit = decode(env(data=dict(data, AppliedAt="2026-12-17T14:17:57+05:00")))
    assert explicit.acknowledges_operation(original, database_timezone="invalid/zone")


def test_shared_response_datetime_parser():
    from arm_one_c import parse_response_datetime
    from datetime import timedelta
    zone = "Asia/Yekaterinburg"
    local = parse_response_datetime("2026-12-17T14:17:57", database_timezone=zone)
    assert local.utcoffset() == timedelta(hours=5)
    assert local.isoformat() == "2026-12-17T14:17:57+05:00"
    assert parse_response_datetime("2026-12-17T09:17:57Z", database_timezone=zone) == local
    assert parse_response_datetime("2026-12-17T14:17:57+03:00", database_timezone=zone).utcoffset() == timedelta(hours=3)
    for value in ("2026-12-17", "14:17:57", "invalid", None):
        with pytest.raises(OneCError) as exc:
            parse_response_datetime(value, database_timezone=zone)
        assert exc.value.code == "invalid_datetime"
    with pytest.raises(OneCError) as exc:
        parse_response_datetime("2026-12-17T14:17:57")
    assert exc.value.code == "timezone_missing"
