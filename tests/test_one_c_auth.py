"""Use the real Requests preparation pipeline without opening a network socket."""
from base64 import b64decode
import json
import traceback

import pytest
import requests
from requests.adapters import BaseAdapter

from arm_one_c import OneCClient, OneCError

RID = 'auth-regression-1'
BASE = {'base_url': 'https://test.invalid/unf/hs/arm', 'timeout': 5}
CYRILLIC_USER = '\u0422\u0435\u0441\u0442\u0410\u0420\u041c'
CYRILLIC_PASSWORD = '\u041f\u0430\u0440\u043e\u043b\u044c:123'


class CaptureAdapter(BaseAdapter):
    def __init__(self, status=200):
        self.status = status
        self.calls = []

    def send(self, request, **kwargs):
        self.calls.append((request, kwargs))
        body = json.loads(request.body)
        response = requests.Response()
        response.status_code = self.status
        response.request = request
        response.url = request.url
        if self.status == 200:
            response.headers['Content-Type'] = 'application/json; charset=utf-8'
            response._content = json.dumps({
                'Result': 'OK', 'Request_ID': body['Request_ID'],
                'Data': {'ready': False}, 'Description': '',
            }).encode('utf-8')
        else:
            response.headers['Content-Type'] = 'text/plain; charset=utf-8'
            response._content = b'Unauthorized'
        response._content_consumed = True
        return response

    def close(self):
        pass


def client_for(username='', password='', status=200):
    adapter = CaptureAdapter(status)
    session = requests.Session()
    session.mount('https://', adapter)
    # Credentials from a supplied Session must not override explicit configuration.
    session.auth = ('unwanted-session-user', 'unwanted-session-password')
    config = dict(BASE, username=username, password=password, user_code='000123')
    client = OneCClient(config, session_factory=lambda: session)
    return client, session, adapter


@pytest.mark.parametrize('username,password', [
    ('api', 'secret'),
    (CYRILLIC_USER, 'secret'),
    ('api', CYRILLIC_PASSWORD),
    (CYRILLIC_USER, CYRILLIC_PASSWORD),
    ('Andr\u00e9', 'p\u00e4ssword'),
    ('api', ' a:b:c '),
    ('api', 'e\u0301'),
    (CYRILLIC_USER, ''),
])
def test_actual_requests_prepares_utf8_basic_without_network(username, password):
    client, session, adapter = client_for(username, password)
    response = client.call('Ping', {'text': '\u0434\u0430\u043d\u043d\u044b\u0435'}, request_id=RID)
    assert response.result == 'OK'
    assert len(adapter.calls) == 1
    prepared, options = adapter.calls[0]
    assert prepared.url == BASE['base_url'] + '/work/obvalka'
    authorization = prepared.headers['Authorization']
    assert authorization.isascii() and authorization.startswith('Basic ')
    assert b64decode(authorization[6:], validate=True) == (username + ':' + password).encode('utf-8')
    assert options['verify'] is True and options['timeout'] == 5
    assert not session.trust_env and session.auth is None
    body = json.loads(prepared.body)
    assert body['User'] == '000123' and body['Request_ID'] == RID
    assert 'password' not in body and 'Authorization' not in body
    assert not response.acknowledges_operation({})


def test_empty_credentials_do_not_emit_authorization():
    client, session, adapter = client_for()
    client.call('Ping', {}, request_id=RID)
    assert 'Authorization' not in adapter.calls[0][0].headers
    assert not session.trust_env and session.auth is None


@pytest.mark.parametrize('username,password', [
    ('bad:name', 'secret'), ('bad\nname', 'secret'),
    ('api', 'secret\r\n'), ('api', 'secret\x00'), ('api', 'secret\x7f'),
])
def test_invalid_credentials_rejected_before_any_request(username, password):
    client_args = dict(BASE, username=username, password=password)
    calls = []
    def forbidden_session():
        calls.append(True)
        pytest.fail('Credentials must be validated before opening a session')
    with pytest.raises(OneCError) as exc:
        client = OneCClient(client_args, session_factory=forbidden_session)
        client.call('Ping', {}, request_id=RID)
    assert exc.value.code == 'configuration' and not calls
    assert password not in str(exc.value)


@pytest.mark.parametrize('field', ['username', 'password'])
def test_bad_unicode_before_mutation_is_not_an_ambiguous_delivery(field):
    cfg = dict(BASE, username='api', password='secret')
    cfg[field] = 'secret-marker\ud800'
    def forbidden_session():
        pytest.fail('No session for a local encoding error')
    client = OneCClient(cfg, session_factory=forbidden_session)
    data = {'database_id': 'db', 'operation_id': RID, 'payload': {}}
    with pytest.raises(OneCError) as exc:
        client.call('ApplyOperation', data, request_id=RID)
    assert exc.value.code == 'authentication_encoding'
    assert exc.value.ambiguous is False
    assert 'secret-marker' not in ''.join(traceback.format_exception(exc.value))


def test_http_401_is_not_retried_with_other_encodings():
    client, _, adapter = client_for(CYRILLIC_USER, CYRILLIC_PASSWORD, status=401)
    result = client.probe()
    assert len(adapter.calls) == 1
    assert result['http_status'] == 401 and result['ok'] is False
    assert CYRILLIC_PASSWORD not in json.dumps(result, ensure_ascii=False)
