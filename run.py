"""Cross-platform WSGI launcher; bind to loopback unless explicitly configured."""
import os
from pathlib import Path

from dotenv import load_dotenv
from waitress import serve

from app import app

if __name__ == '__main__':
    load_dotenv(Path(__file__).resolve().parent / '.env')
    serve(app, host=os.getenv('ARM_HOST', '127.0.0.1'),
          # Long-running SSE connections occupy worker threads in Waitress.
          # Leave spare capacity for SQLite writes, settings and REST endpoints.
          port=int(os.getenv('ARM_PORT', '8000')), threads=12)
