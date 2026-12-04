"""Starter Flask server. The v5 interface still uses browser-side demo data."""
from flask import Flask, jsonify, render_template


def create_app():
    app = Flask(__name__)

    @app.get('/')
    def index():
        return render_template('index.html')

    @app.get('/api/health')
    def health():
        return jsonify(status='ok', mode='demo', one_c_connected=False,
                       physical_scales_connected=False)

    return app


app = create_app()
