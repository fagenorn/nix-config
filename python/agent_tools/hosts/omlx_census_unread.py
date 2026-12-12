"""What the memory watch's `census_unread` alert says about the processes while the census cannot read.

The alert's figures come from one `ps -axwwo user=,pid=,args=` listing (never `footprint`): the live
processes per user (every user), most first, and the `COMMAND_LINES` command lines held by the most processes, with
their counts (a tie by command text). A command line is shown through `shown_words`, the one formatter every watch
alert uses for a command: the value of a `NAME=value` word, of a credential option (`--token VALUE`,
`--password=VALUE`), of an `Authorization:` header (`Bearer VALUE` too), of a bearer or basic scheme and the
password of a `://user:password@` address is replaced by `<redacted>`, and each word is cut to `WORD` characters;
the whole line is cut to `LINE` characters. Processes are grouped by their whole command line before that. A failed
or empty listing is said in the alert instead of the figures.
"""

import re

from agent_tools.system.shown_words import shown_words

COMMAND_LINES = 5
LINE = 200
ROW = re.compile(r"^\s*(\S+)\s+(\d+)\s+(.*?)\s*$")


def shown(command: str) -> str:
    """`command` as an alert shows it: credential values redacted, long words and the whole line cut."""
    line = " ".join(shown_words(command.split()))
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
    counted = sorted(users.items(), key=lambda item: (-item[1], item[0]))
    top = sorted(((shown(command), count) for command, count in commands.items()), key=lambda item: (-item[1], item[0]))
    return (
        "Live processes per user: " + ", ".join(f"{user} {count}" for user, count in counted) + ". "
        "Command lines held by the most processes: "
        + "; ".join(f"{count} x {command}" for command, count in top[:COMMAND_LINES]) + "."
    )
