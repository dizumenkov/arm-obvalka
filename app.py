"""Flask workstation with durable local SQLite weighing journals."""
from flask import Flask, jsonify, render_template

from arm_settings import register_settings
from arm_identity import register_identity


def create_app(instance_path=None):
    kwargs = {'instance_path': instance_path} if instance_path is not None else {}
    app = Flask(__name__, **kwargs)
    register_settings(app)
    register_identity(app)

    @app.get('/')
    def index():
        return render_template('index.html')

    @app.get('/api/health')
    def health():
        return jsonify(status='ok', mode='local_sqlite', one_c_connected=False,
                       physical_scales_connected=False)

    return app


app = create_app()
