"""Reference stdlib attributes assigned across the codebase so vulture sees them as used."""

import argparse
import shlex


def test_stdlib_attributes_whitelisted_for_vulture() -> None:
    lexer = shlex.shlex()
    parser = argparse.ArgumentParser(allow_abbrev=False)

    assert isinstance(lexer.commenters, str)
    assert isinstance(lexer.whitespace, str)
    assert isinstance(lexer.whitespace_split, bool)
    assert parser.description is None
