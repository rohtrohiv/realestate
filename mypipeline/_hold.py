"""Single source of truth for hold/resume mutations on a pipeline item.

Three coupled fields encode hold lifecycle:

* ``status`` — ``"on_hold"`` while held; restored to the prior value after resume.
* ``held_ts`` — timestamp of the most recent hold start (preserved across resume
  for forensics).
* ``resumed_ts`` — timestamp of the most recent resume. ``None``/absent while
  currently held.

Invariant: ``(held_ts AND NOT resumed_ts) ⇔ (status == "on_hold")``.

The four legitimate states:

==========  ============  ==============  =================
held_ts     resumed_ts    status          meaning
==========  ============  ==============  =================
absent      absent        not on_hold     never held
present     absent        on_hold         currently held
present     present       not on_hold     held then resumed
any         any           mismatch        DRIFT (the bug)
==========  ============  ==============  =================

Every code path that mutates hold state — the UI button at
``mypipeline/views.py:toggle_hold``, future bulk-hold scripts, ad-hoc edits —
must call ``set_held()`` / ``set_resumed()`` here. Direct mutation of the
three fields anywhere else can produce drift; the read-side detector in
``views._scan_stages`` is the safety net but Tier B (these helpers) is the
durable fix.
"""
from __future__ import annotations

from datetime import datetime, timezone


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def set_held(data: dict, *, held_by: str = "", reason: str = "") -> dict:
    """Mutate ``data`` in-place to a coherent on-hold state.

    Idempotent: a second call on an already-held item is a no-op (does NOT
    refresh ``held_ts`` / ``held_by`` / ``reason`` — those are tied to the
    original hold event). To replace hold metadata, call ``set_resumed()``
    first, then ``set_held()`` again with the new metadata.
    """
    if data.get("status") == "on_hold":
        return data  # already held; preserve original hold metadata
    data.setdefault("hold_prev_status", data.get("status") or "research")
    data["status"] = "on_hold"
    data["held_ts"] = _now_iso()
    # Re-hold after a prior resume: clear the stale resumed_ts so the invariant
    # (held_ts AND NOT resumed_ts) ⇔ on_hold holds again.
    data.pop("resumed_ts", None)
    if held_by:
        data["held_by"] = held_by
    if reason:
        data["hold_reason"] = reason
    return data


def set_resumed(data: dict) -> dict:
    """Mutate ``data`` in-place to restore the prior status.

    Idempotent on an already-resumed item. Preserves ``held_ts`` for
    forensics — the invariant relies on ``resumed_ts`` being set here so
    previously-held items don't trip the drift detector.
    """
    if data.get("status") != "on_hold":
        return data
    prev = data.pop("hold_prev_status", None) or "research"
    data["status"] = prev
    data["resumed_ts"] = _now_iso()
    return data


def is_currently_held(data: dict) -> bool:
    """Return True if the item is currently in a held state per the invariant.

    ``held_ts`` set AND ``resumed_ts`` not set ⇔ on_hold.
    """
    return bool(data.get("held_ts")) and not bool(data.get("resumed_ts"))


def invariant_violated(data: dict) -> bool:
    """Return True if the on-disk state breaks the hold invariant.

    Used by the read-side drift detector + the find_hold_drift.py script.
    """
    return is_currently_held(data) != (data.get("status") == "on_hold")


# ─── inline tests (run: ``python -m mypipeline._hold``) ─────────────────────

if __name__ == "__main__":
    # 1. never-held -> held
    d = {"status": "research"}
    set_held(d, held_by="me", reason="weekend")
    assert d["status"] == "on_hold", d
    assert d["hold_prev_status"] == "research"
    assert d["held_ts"]
    assert "resumed_ts" not in d
    assert d["held_by"] == "me"
    assert d["hold_reason"] == "weekend"
    assert is_currently_held(d)
    assert not invariant_violated(d)
    print("PASS: never-held -> held")

    # 2. idempotency on already-held
    held_ts_first = d["held_ts"]
    set_held(d, held_by="ignored", reason="ignored")
    assert d["held_ts"] == held_ts_first, "set_held should NOT refresh held_ts on already-held"
    assert d["held_by"] == "me", "set_held should NOT clobber held_by on already-held"
    print("PASS: idempotent set_held")

    # 3. held -> resumed (held_ts preserved, resumed_ts set, status restored)
    set_resumed(d)
    assert d["status"] == "research"
    assert d["held_ts"], "held_ts must persist for forensics"
    assert d["resumed_ts"]
    assert "hold_prev_status" not in d
    assert not is_currently_held(d)
    assert not invariant_violated(d)
    print("PASS: held -> resumed (held_ts preserved)")

    # 4. idempotency on already-resumed
    set_resumed(d)
    assert d["status"] == "research"
    print("PASS: idempotent set_resumed")

    # 5. re-hold clears resumed_ts (invariant restoration)
    set_held(d, held_by="me2", reason="again")
    assert d["status"] == "on_hold"
    assert "resumed_ts" not in d, "re-hold must clear stale resumed_ts"
    assert is_currently_held(d)
    assert not invariant_violated(d)
    print("PASS: re-hold clears resumed_ts")

    # 6. drift detection — held_ts without on_hold status
    drift = {"status": "research", "held_ts": "2026-04-22T08:00:00-05:00"}
    assert is_currently_held(drift)
    assert invariant_violated(drift), "drift case must trip the detector"
    print("PASS: drift detection (held_ts without on_hold)")

    # 7. drift detection — on_hold without held_ts
    drift2 = {"status": "on_hold"}
    assert not is_currently_held(drift2)
    assert invariant_violated(drift2)
    print("PASS: drift detection (on_hold without held_ts)")

    # 8. resumed item with held_ts is NOT drift (regression of v1 invariant)
    resumed = {"status": "research", "held_ts": "2026-04-22T08:00:00-05:00",
               "resumed_ts": "2026-04-23T08:00:00-05:00"}
    assert not invariant_violated(resumed), "resumed items with held_ts must NOT trip the detector"
    print("PASS: resumed item not flagged as drift")

    print("\nAll hold-helper tests passed.")
