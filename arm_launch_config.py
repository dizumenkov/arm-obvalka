"""Print effective host and port for the Windows launcher."""
import os
from pathlib import Path
from dotenv import load_dotenv

if __name__ == '__main__':
    load_dotenv(Path(__file__).resolve().parent / '.env', override=True)
    print(os.getenv('ARM_HOST', '127.0.0.1'), int(os.getenv('ARM_PORT', '8000')))
