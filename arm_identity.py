"""Persistent identity of this Flask installation, separate from editable settings.

No identity is generated until the first explicit read. Existing or corrupt files
are never replaced. Atomic, exclusive publication also handles concurrent workers.
"""
import ipaddress
import json
import os
from pathlib import Path
import tempfile
from urllib.parse import urlsplit
from uuid import UUID, uuid4


class IdentityError(ValueError):
    """Stored identity is invalid; recovery requires an administrator."""


class WorkstationIdentity:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.path = self.directory / 'workstation.json'

    def _read(self):
        if self.path.is_symlink():
            raise IdentityError('Identity must not be a symbolic link')
        with self.path.open('r', encoding='utf-8') as stream:
            raw = stream.read(2049)
        if len(raw) > 2048:
            raise IdentityError('Identity file exceeds the permitted size')
        try:
            data = json.loads(raw)
            if (not isinstance(data, dict) or set(data) != {'version', 'workstation_id'}
                    or type(data['version']) is not int or data['version'] != 1
                    or not isinstance(data['workstation_id'], str)):
                raise ValueError
            value = UUID(data['workstation_id'])
            if value.int == 0 or str(value) != data['workstation_id']:
                raise ValueError
            return str(value)
        except (ValueError, TypeError, AttributeError) as exc:
            raise IdentityError('Invalid stored workstation identity') from exc

    def get(self):
        try:
            return self._read()
        except FileNotFoundError:
            pass
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        value = str(uuid4())
        fd, temporary = tempfile.mkstemp(prefix='.workstation-', suffix='.tmp', dir=self.directory)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                json.dump({'version': 1, 'workstation_id': value}, stream, indent=2)
                stream.write('\n')
                stream.flush()
                os.fsync(stream.fileno())
            try:
                # Unlike replace(), link() cannot overwrite another process's ID.
                # This requires a local filesystem with hard-link support (NTFS/ext4).
                os.link(temporary, self.path)
            except FileExistsError:
                pass
            if os.name == 'posix':
                directory_fd = os.open(self.directory, os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            return self._read()
        finally:
            os.unlink(temporary)


def register_identity(app):
    from flask import Blueprint, jsonify, request

    store = WorkstationIdentity(app.instance_path)
    app.extensions['arm_identity'] = store
    bp = Blueprint('arm_identity', __name__)

    @bp.get('/api/workstation/identity')
    def identity():
        # Same local-only trust boundary as administrative workstation settings.
        try:
            local = ipaddress.ip_address(request.remote_addr or '').is_loopback
            host = urlsplit('//' + request.host).hostname
        except ValueError:
            local, host = False, None
        if (not local or host not in ('localhost', '127.0.0.1', '::1')
                or request.headers.get('Sec-Fetch-Site') == 'cross-site'):
            return jsonify(error='Идентификатор АРМ доступен только локально.'), 403
        try:
            return jsonify(workstation_id=store.get())
        except (IdentityError, OSError, UnicodeError):
            app.logger.warning('Workstation identity is unavailable; existing file left unchanged')
            return jsonify(error='Не удалось прочитать или сохранить идентификатор АРМ. Проверьте instance/workstation.json и права доступа.'), 503

    @bp.after_request
    def no_cache(response):
        response.headers['Cache-Control'] = 'no-store'
        return response

    app.register_blueprint(bp)
