"""The `time.monotonic()` reading taken when this module is first imported: the age the console's start line counts from (issue 2728).

`console.py` imports it before every other module, so the line's ages include the time its other imports take. It imports only `time`.
"""
import time

STARTED = time.monotonic()
