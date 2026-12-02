"""`--stdin-args`: agent-written flag values that arrive on standard input instead of the command line (issue 2165).

The engine passes a value an agent step wrote to a platform command as one JSON list of `[flag, word]` pairs on that
command's standard input, behind the one word `--stdin-args` in argv, so model text never reaches a command line the
lifecycle guard reads. `expand` replaces that word with the pairs, flag then word, before `parse_args` runs: argparse
types and required checks answer exactly as they do for flags given in argv.

A payload that is not a JSON list of two-string lists, or a flag that appears twice (in the payload, or there and
in the rest of argv), is a usage error: `expand` calls the parser's own `error`, so each module answers as it
answers any usage error.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence

FLAG = "--stdin-args"


def expand(argv: Sequence[str] | None, parser: argparse.ArgumentParser) -> list[str]:
    """`argv` (`sys.argv[1:]` when None) with `--stdin-args` replaced by the flag and word pairs read from stdin."""
    words = list(sys.argv[1:] if argv is None else argv)
    if FLAG not in words:
        return words
    at = words.index(FLAG)
    try:
        payload = json.loads(sys.stdin.read())
    except ValueError:
        parser.error(f"{FLAG} needs standard input holding a JSON list of [flag, word] pairs")
    if not isinstance(payload, list) or not all(
            isinstance(pair, list) and len(pair) == 2 and all(isinstance(word, str) for word in pair)
            for pair in payload):
        parser.error(f"{FLAG} needs standard input holding a JSON list of [flag, word] pairs")
    rest = words[:at] + words[at + 1:]
    flags = [flag for flag, _ in payload]
    named = {word.split("=", 1)[0] for word in rest if word.startswith("--")}
    for flag in dict.fromkeys(flags):
        if flags.count(flag) > 1 or flag in named:
            parser.error(f"{FLAG} names {flag} twice")
    return words[:at] + [word for pair in payload for word in pair] + words[at + 1:]
