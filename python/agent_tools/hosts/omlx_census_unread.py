"""What the memory watch's `census_unread` alert says about the processes while the census cannot read.

The alert's figures come from one `ps -axwwo user=,pid=,args=` listing (never `footprint`): the live
processes per user, most first, and the `COMMAND_LINES` command lines held by the most processes, with their
counts (a tie by command text). A command line is shown with the value of each `NAME=value` word replaced by
`<redacted>`, each word cut to `WORD` characters and the whole to `LINE` characters; processes are grouped by
their whole command line before that. A failed or empty listing is said in the alert instead of the figures.
"""

import re

COMMAND_LINES = 5
USERS = 10
WORD = 60
LINE = 200
ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
ROW = re.compile(r"^\s*(\S+)\s+(\d+)\s+(.*?)\s*$")


def shown(command: str) -> str:
    """`command` as an alert shows it: assignment values redacted, long words and the whole line cut."""
    words = []
    for word in command.split():
        if ASSIGNMENT.match(word):
            word = word.partition("=")[0] + "=<redacted>"
        words.append(word if len(word) <= WORD else word[:WORD] + "…")
    line = " ".join(words)
    return (line if len(line) <= LINE else line[:LINE] + "…") or "(no command)"


def summarize(listing: str) -> str:
    """The users' process counts and the most held command lines of a `user=,pid=,args=` listing; ValueError for none."""
    users: dict[str, int] = {}
    commands: dict[str, int] = {}
    for line in listing.splitlines():
        match = ROW.match(line)
        if match:
            users[match.group(1)] = users.get(match.group(1), 0) + 1
            commands[match.group(3)] = commands.get(match.group(3), 0) + 1
    if not users:
        raise ValueError("ps printed nothing")
    counted = sorted(users.items(), key=lambda item: (-item[1], item[0]))[:USERS]
    top = sorted(((shown(command), count) for command, count in commands.items()), key=lambda item: (-item[1], item[0]))
    return (
        "Live processes per user: " + ", ".join(f"{user} {count}" for user, count in counted) + ". "
        "Command lines held by the most processes: "
        + "; ".join(f"{count} x {command}" for command, count in top[:COMMAND_LINES]) + "."
    )
