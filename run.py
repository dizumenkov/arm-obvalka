"""Cross-platform WSGI launcher; bind to loopback unless explicitly configured."""
import logging
import os
import sys
import warnings
from pathlib import Path

from dotenv import load_dotenv
from waitress import serve

from app import app

if __name__ == '__main__':
    # Print application/Flask/Waitress warnings and exceptions as they occur.
    # Console output remains visible in the window created by start_arm.bat.
    logging.basicConfig(
        level=logging.WARNING,
        format='%(asctime)s [%(levelname)s] %(name)s: %(message)s',
        stream=sys.stderr,
        force=True,
    )
    logging.captureWarnings(True)
    warnings.simplefilter('default')
    logging.getLogger('waitress').setLevel(logging.INFO)
    load_dotenv(Path(__file__).resolve().parent / '.env', override=True)
    print(f"ARM listening configuration: {os.getenv('ARM_HOST', '127.0.0.1')}:{os.getenv('ARM_PORT', '8000')}", flush=True)
    serve(app, host=os.getenv('ARM_HOST', '127.0.0.1'),
          # Long-running SSE connections occupy worker threads in Waitress.
          # Leave spare capacity for SQLite writes, settings and REST endpoints.
          port=int(os.getenv('ARM_PORT', '8000')), threads=12)
