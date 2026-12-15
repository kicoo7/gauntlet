"""A stand-in for any command the gate runs: `fake_env.py <file> <tag>`.

It adds one JSON line to <file> with <tag>, the folder it ran in and the environment it was
started with, so that a test can tell which variables the gate passed on to which command.
"""

import json
import os
import sys


def main(arguments: list[str]) -> int:
    record = {"tag": arguments[1], "cwd": os.getcwd(), "env": dict(os.environ)}
    with open(arguments[0], "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
