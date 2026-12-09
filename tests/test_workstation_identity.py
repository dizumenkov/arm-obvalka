from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
import json
import multiprocessing
import os
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from arm_identity import IdentityError, WorkstationIdentity, register_identity


def read_identity(directory):
    return WorkstationIdentity(directory).get()


def test_created_once_and_survives_new_store(tmp_path):
    store = WorkstationIdentity(tmp_path)
    assert not store.path.exists()
    value = store.get()
    assert UUID(value).version == 4
    raw = store.path.read_bytes()
    stat = store.path.stat()
    assert store.get() == WorkstationIdentity(tmp_path).get() == value
    assert store.path.read_bytes() == raw
    assert store.path.stat().st_mtime_ns == stat.st_mtime_ns
    assert json.loads(raw) == {'version': 1, 'workstation_id': value}
    if os.name == 'posix':
        assert stat.st_mode & 0o777 == 0o600
    assert not list(tmp_path.glob('.workstation-*.tmp'))


def test_distinct_installations(tmp_path):
    assert read_identity(tmp_path/'a') != read_identity(tmp_path/'b')


def test_concurrent_store_objects_return_one_id(tmp_path):
    with ThreadPoolExecutor(max_workers=16) as pool:
        ids = list(pool.map(read_identity, [tmp_path]*48))
    assert len(set(ids)) == 1
    assert read_identity(tmp_path) == ids[0]
    assert not list(tmp_path.glob('.workstation-*.tmp'))


def test_concurrent_processes_return_one_id(tmp_path):
    with ProcessPoolExecutor(max_workers=4, mp_context=multiprocessing.get_context('spawn')) as pool:
        ids = list(pool.map(read_identity, [str(tmp_path)]*12))
    assert len(set(ids)) == 1
    assert not list(tmp_path.glob('.workstation-*.tmp'))


@pytest.mark.parametrize('data', [
    '', '{broken', '{}', '[]',
    json.dumps({'version': 2, 'workstation_id': str(uuid4())}),
    json.dumps({'version': True, 'workstation_id': str(uuid4())}),
    json.dumps({'version': 1, 'workstation_id': None}),
    json.dumps({'version': 1, 'workstation_id': 'not-a-uuid'}),
    json.dumps({'version': 1, 'workstation_id': '00000000-0000-0000-0000-000000000000'}),
    'x'*2049,
])
def test_corrupt_identity_is_not_replaced(tmp_path, data):
    path = tmp_path/'workstation.json'
    path.write_text(data)
    with pytest.raises(IdentityError):
        read_identity(tmp_path)
    assert path.read_text() == data


def test_symlink_rejected(tmp_path):
    other = tmp_path/'other.json'
    other.write_text(json.dumps({'version': 1, 'workstation_id': str(uuid4())}))
    try:
        (tmp_path/'workstation.json').symlink_to(other)
    except OSError:
        pytest.skip('No symlink permission')
    with pytest.raises(IdentityError):
        read_identity(tmp_path)


def test_failed_atomic_publication_has_no_fabricated_id(tmp_path, monkeypatch):
    def fail(*args):
        raise PermissionError('simulated')
    monkeypatch.setattr(os, 'link', fail)
    with pytest.raises(PermissionError):
        read_identity(tmp_path)
    assert not (tmp_path/'workstation.json').exists()
    assert not list(tmp_path.glob('.workstation-*.tmp'))


def test_editable_settings_do_not_affect_identity(tmp_path):
    value = read_identity(tmp_path)
    (tmp_path/'settings.json').write_text('{"one_c":{"base_url":"changed"}}')
    assert read_identity(tmp_path) == value
    (tmp_path/'settings.json').unlink()
    assert read_identity(tmp_path) == value


def test_flask_endpoint_readonly_local_and_persistent(tmp_path):
    flask = pytest.importorskip('flask')
    def create():
        app = flask.Flask(__name__, instance_path=str(tmp_path))
        register_identity(app)
        return app.test_client()
    client = create()
    result = client.get('/api/workstation/identity')
    assert result.status_code == 200
    assert result.headers['Cache-Control'] == 'no-store'
    value = result.json['workstation_id']
    assert create().get('/api/workstation/identity').json['workstation_id'] == value
    assert client.post('/api/workstation/identity', json={}).status_code == 405
    assert client.put('/api/workstation/identity', json={'workstation_id': str(uuid4())}).status_code == 405
    assert client.get('/api/workstation/identity', environ_overrides={'REMOTE_ADDR':'192.0.2.1'}).status_code == 403
    assert client.get('/api/workstation/identity', base_url='http://evil.test').status_code == 403
    assert client.get('/api/workstation/identity', headers={'Sec-Fetch-Site':'cross-site'}).status_code == 403
    (tmp_path/'workstation.json').write_text('broken')
    error = client.get('/api/workstation/identity')
    assert error.status_code == 503 and 'workstation_id' not in error.json
    assert (tmp_path/'workstation.json').read_text() == 'broken'
