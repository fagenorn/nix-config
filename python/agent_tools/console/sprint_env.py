"""`sprint_env`: the one source of a manager session's two variables and of the sprint-id pattern (#2901).

The console sets `CONSOLE_SPRINT_ID` and `CONSOLE_SPRINT_SECRET` in a manager's session
(`manager.ID_ENV`, `manager.SECRET_ENV`), and a sprint id is 16 lowercase hex characters
(`sprints.SPRINT_ID`). `manager` and `sprints` bind these names from here, so each is one object.
This module imports only `re`, so the release command's import path (`release_card`) can read the
names without loading `manager` or `sprints`.
"""

import re

ID_ENV = "CONSOLE_SPRINT_ID"
SECRET_ENV = "CONSOLE_SPRINT_SECRET"
SPRINT_ID = re.compile(r"[0-9a-f]{16}")
