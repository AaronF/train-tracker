import os
import sys
from pathlib import Path

# Log to stdout, not connection.log, when watch_trains is imported in tests.
os.environ.setdefault("LOG_FILE", "")
os.environ.setdefault("PRINT_SEGMENTS", "0")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
