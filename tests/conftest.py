import os
import sys
from pathlib import Path

os.environ.setdefault("PRINT_SEGMENTS", "0")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
