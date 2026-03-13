import sys
from pathlib import Path

# Add the project root to sys.path so tests can import top-level modules
# (e.g., `from ax_grader import ...`, `from pipeline.redact import ...`).
sys.path.insert(0, str(Path(__file__).resolve().parent))
