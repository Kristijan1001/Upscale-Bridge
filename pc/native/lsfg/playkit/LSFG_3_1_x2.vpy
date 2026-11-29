from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent / "LSFG"))
from jub_lsfg import mpv_entry
mpv_entry(globals(), 2)
