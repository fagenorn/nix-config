"""How a command is shown outside the host: credential values redacted, each word cut.

`shown_words` is the one formatter every watch alert and every world-readable record uses for a command: the value
of a `NAME=value` word, of a credential option (`--token VALUE`, `--password=VALUE`), of an `Authorization:`
header (`Bearer VALUE` too), of a bearer or basic scheme and the password of a `://user:password@` address is
replaced by `<redacted>`, and each word is cut to `WORD` characters. It lives in the shared area so the delivery
area (the verify history) and the hosts area (the watch alerts) both use it without importing each other.
"""

import re

WORD = 60
REDACTED = "<redacted>"
ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
CREDENTIAL = re.compile(r"token|secret|passw|credential|api[-_]?key|auth|bearer|private[-_]?key|cookie", re.IGNORECASE)
OPTION = re.compile(r"^--?([A-Za-z][A-Za-z0-9_.-]*)(=.*)?$")
HEADER = re.compile(r"^(proxy-)?authorization:?$", re.IGNORECASE)
SCHEME = re.compile(r"^(bearer|basic)$", re.IGNORECASE)
HEADER_SCHEME = re.compile(r"^(bearer|basic|token)$", re.IGNORECASE)
ADDRESS_PASSWORD = re.compile(r"(://[^/\s:@]*:)[^/\s@]+@")


def shown_words(words: list[str]) -> list[str]:
    """`words` as an alert shows them: credential values redacted, each long word cut."""
    shown, hide = [], None
    for word in words:
        bare = word.strip("\"'")
        option = OPTION.match(bare)
        if hide == "header" and HEADER_SCHEME.match(bare):
            hide = "value"
        elif hide is not None:
            hide, word = None, REDACTED
        elif HEADER.match(bare):
            hide = "header"
        elif SCHEME.match(bare):
            hide = "value"
        elif ASSIGNMENT.match(bare) or (option and option.group(2) and CREDENTIAL.search(option.group(1))):
            word = word.partition("=")[0] + "=" + REDACTED
        elif option and CREDENTIAL.search(option.group(1)):
            hide = "value"
        word = ADDRESS_PASSWORD.sub(r"\1" + REDACTED + "@", word)
        shown.append(word if len(word) <= WORD else word[:WORD] + "…")
    return shown
