lane: direct.
Issue {{run.issue}} was merged by pull request {{read.pr}} of {{run.repo}}. Some of its acceptance criteria are measured by a posted result: the criterion's measure asks that a result be posted on the issue or the pull request. Find, for each, the comment that holds it. Change nothing.
The criteria, each with its id and the measure it asks: {{measures.asked}}

Read the comments of the issue and of the pull request with read-only commands only. For each criterion cite the URL of the one comment holding the result its measure names (https://github.com/{{run.repo}}/issues/{{run.issue}}#issuecomment-<id>, or the pull request's own address with #issuecomment-<id>), a comment that holds the numbers or the result itself, never a comment that only promises it. A criterion whose result no comment holds is cited with an empty url.
Return citations with one entry per criterion, its id and its url, and verdict cited.
