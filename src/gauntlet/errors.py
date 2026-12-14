EXIT_OK = 0
EXIT_CHECK_FAILED = 1
EXIT_USAGE = 2
EXIT_ASK_USER = 3

RETRY = "fix the problem above, then run the same command again"


class UsageError(Exception):
    """A usage or environment problem. The command stops with exit code 2 and `next_step` tells
    the host agent how to recover."""

    def __init__(self, message: str, next_step: str = RETRY) -> None:
        super().__init__(message)
        self.next_step = next_step
