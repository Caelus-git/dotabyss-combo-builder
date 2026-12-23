"""All readers share this switch. Never fall back to a second tree."""
import os
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]
DC_ROOT = Path(os.environ.get("DOTABYSS_DC_ROOT") or PROJECT / "snapshot_dc_20261213/dotabyss_datacenter").resolve()
