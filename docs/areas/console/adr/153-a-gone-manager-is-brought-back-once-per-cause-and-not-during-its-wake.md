# ADR-console-153 — A gone manager is brought back once per cause, and not while its wake is under way

Context: Retry and Continue skip the two minutes (ADR-console-124), so one pressed after a wake and before its session was listed woke the same session twice; and an open owner card was a cause on every round (#2520).

Decision: `revive.wake_in_flight` holds while the later of the last ok, not-back wake revival and a message's `woken_at` is after `_wake_seen_ms` (the later of `_last_listed` and the session's folded reading) and under `GONE_AFTER_MS` old. `retry_manager` (a gone or missing manager) and `continue_sprint` then refuse `WAKING` before they reserve or append anything. A restart resets `_last_listed`, so a wake across one no longer blocks: accepted.

`revive.cause` takes `card_ms`, the newest open card's time (`view.sprint_card_ms`): `CARD` holds only while no ok revival is at or after it, so a card brings its manager back once; a new card, a message, an answer or an ended run is due again. `_listed_move_due` reads the cause with `cards=False`: a listed idle manager only waiting on the owner is not moved. The poll reads that cause before it advances `_last_listed`, which a standing move keeps, so a run that ended between polls counts.

Nothing new is stored: all of it reads folded rows. Rejected: an in-memory set of answered cards, lost on restart.
