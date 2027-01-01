"""Print the launch fields for a Verdant image without touching its workspace."""
from pathlib import Path
import sys


def launch_fields():
    script = Path(__file__).resolve().parents[1] / "run.py"
    return {
        "executable": sys.executable,
        "memory_argument": f'-E -s -X utf8 -u "{script}" --verdant --allocated-mem {{memory}}',
        "extra_args": "--host 127.0.0.1 --port {port} --no-auto-op-local",
    }


if __name__ == "__main__":
    for key, value in launch_fields().items():
        print(f"{key} = {value}")
