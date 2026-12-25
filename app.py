"""Flask workstation with durable local SQLite weighing journals."""
from flask import Flask, jsonify, render_template, request
import ipaddress
from urllib.parse import urlsplit

from arm_settings import register_settings
from arm_identity import register_identity


def create_app(instance_path=None):
    kwargs = {'instance_path': instance_path} if instance_path is not None else {}
    app = Flask(__name__, **kwargs)
    register_settings(app)
    register_identity(app)

    @app.get('/')
    def index():
        try:
            local = (ipaddress.ip_address(request.remote_addr or '').is_loopback
                     and urlsplit('//'+request.host).hostname in ('localhost','127.0.0.1','::1'))
        except ValueError:
            local = False
        return render_template('index.html', remote_view=not local)

    @app.get('/api/health')
    def health():
        return jsonify(status='ok', mode='local_sqlite', one_c_connected=False,
                       physical_scales_connected=False)

    return app


app = create_app()
