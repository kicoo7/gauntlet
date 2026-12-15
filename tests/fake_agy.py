"""A stand-in for Antigravity's command: `fake_agy.py <list file | signed-out> models`.

Like `agy models` it prints a progress line on stderr and then the models on stdout, one per
line: the ID, a tab and the label. The models are the content of <list file>. With `signed-out`
in its place it stops the way `agy models` stops without an account, and when the file is
missing the way it stops when it cannot reach its service: nothing on stdout, an error line on
stderr and exit code 1.
"""

import sys
from pathlib import Path

SIGNED_OUT = (
    "Error: Please sign in to view available models. Launch the CLI without arguments to sign in."
)
UNREACHABLE = "Error: timed out waiting for available models"


def main(arguments: list[str]) -> int:
    if arguments[1:] != ["models"]:
        print("fake_agy.py stands in for 'agy models' only", file=sys.stderr)
        return 2
    print("Fetching available models...", file=sys.stderr)
    listed = Path(arguments[0])
    if arguments[0] == "signed-out" or not listed.exists():
        print(SIGNED_OUT if arguments[0] == "signed-out" else UNREACHABLE, file=sys.stderr)
        return 1
    sys.stdout.write(listed.read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
