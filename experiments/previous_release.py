"""Build the actual earlier alpha for the upgrade exercise, in a detached tree."""
from pathlib import Path
import subprocess
import sys
import tempfile

REVISION = "9cec4101a7410a5dbc9e87234a4535218ec762ae"
out = Path(sys.argv[1]).resolve()
with tempfile.TemporaryDirectory() as directory:
    tree = Path(directory) / "old"
    subprocess.run(["git", "worktree", "add", "--detach", str(tree), REVISION], check=True)
    try:
        subprocess.run([sys.executable, "-m", "pip", "wheel", "--no-deps", "-w", str(out), str(tree)],
                       check=True)
    finally:
        subprocess.run(["git", "worktree", "remove", "--force", str(tree)], check=True)
