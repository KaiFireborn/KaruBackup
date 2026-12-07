import os
import sys
from pathlib import Path

if __name__ == "__main__":
    script = Path(__file__).resolve().parent / ".src/run_overdue_backups.py"
    os.execv(sys.executable, [sys.executable, str(script), *sys.argv[1:]])
