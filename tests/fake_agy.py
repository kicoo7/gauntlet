"""A stand-in for Antigravity's command: `fake_agy.py <list file> models`.

Like `agy models` it prints a progress line on stderr and then the models on stdout, one per
line: the ID, a tab and the label. The models are the content of <list file>. When that file is
missing it stops the way `agy models` stops when it cannot reach its service: nothing on stdout,
an error line on stderr and exit code 1.
"""

import sys
from pathlib import Path


def main(arguments: list[str]) -> int:
    if arguments[1:] != ["models"]:
        print("fake_agy.py stands in for 'agy models' only", file=sys.stderr)
        return 2
    print("Fetching available models...", file=sys.stderr)
    listed = Path(arguments[0])
    if not listed.exists():
        print("Error: timed out waiting for available models", file=sys.stderr)
        return 1
    sys.stdout.write(listed.read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
