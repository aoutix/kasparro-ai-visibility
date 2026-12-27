"""Create/upgrade the SQLite schema at DATABASE_PATH (idempotent). The server also does this on startup.

    .venv/bin/python -m scripts.init_db
"""
from app.config import load_settings
from app.db import connect, init_db

if __name__ == "__main__":
    s = load_settings()
    init_db(connect(s.database_path))
    print(f"schema ready at {s.database_path}")
