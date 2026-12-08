"""The lines the `owner-check-steps` screenshot's held-check card carries (why only the owner can, the steps,
the pass condition, what it holds open), in the item's `held_check` shape. A base console ignores the member, so
the same seed gives the bare card as the before picture."""

HELD_CHECK_PARTS = [
    {"part": "why", "text": "Only you can check this: taste, only you judge how the card reads"},
    {"part": "steps", "text": "Steps: open the console on eleven-m5 at http://127.0.0.1:27184"},
    {"part": "pass", "text": "A pass: every part reads at 1440 and 480 px"},
    {"part": "blocks", "text": 'It holds back "Importer resumes after a crash"; '
                               '"Checkpoint the import" and "Resume from the checkpoint" wait on it.'},
]
