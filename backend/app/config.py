import os
from pathlib import Path
from dotenv import load_dotenv

BASE = Path(__file__).resolve().parents[1]
load_dotenv(BASE / '.env')
DATA = Path(os.getenv('DATA_DIR', './data'))
if not DATA.is_absolute():
    DATA = BASE / DATA
DATA.mkdir(parents=True, exist_ok=True)
DB = DATA / 'sprintpulse.sqlite3'
MEM0_KEY = os.getenv('MEM0_API_KEY', '')
NEBIUS_KEY = os.getenv('NEBIUS_API_KEY', '')
MODEL = os.getenv('NEBIUS_MODEL', '')
ORIGIN = os.getenv('FRONTEND_ORIGIN', 'http://localhost:3000')
