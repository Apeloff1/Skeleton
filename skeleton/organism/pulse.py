"""Execute one operator decision. Only contact and pulse enter the runtime."""
from __future__ import annotations

import hashlib
from typing import Any, Dict, Optional


def _stimulus(org, explicit: str, acted: Dict[str, Any]) -> str:
    """Advance one rotor. On a repeat, try an unclaimed source without losing the hint."""
    from skeleton.organism.runloop import rotate_stimulus
    from skeleton.organism.runtime import last

    root = getattr(org, "root", None)
    stim = rotate_stimulus(int(org.steps or 0), explicit, root=root).strip() or "plan"
    digest = hashlib.sha256(stim.encode("utf-8")).hexdigest()[:16]
    if last(root).get("hash") == digest:
        from skeleton.organism.fieldwalk import claim, unbound

        row = next(iter(unbound(root)), None)
        if row:
            claimed = claim(org, row, root=root, track_follow=False)
            if claimed.get("ok"):
                acted.update(rotated=1, bound=claimed["topic"], cursor=claimed)
                stim = " ".join(filter(None, (explicit, row["topic"], row["url"])))
    acted["stimulus"] = stim.split()[0]
    return stim


def _execute(org, *, neo, stimulus: str) -> Dict[str, Any]:
    from skeleton.kernel.governor import tick
    from skeleton.organism.next import hint

    nxt = hint(org, neo=neo)
    code = nxt.get("code")
    acted: Dict[str, Any] = {"code": code}
    rt: Dict[str, Any] = {}
    ok = True
    gov = tick(root=getattr(org, "root", None), persist=code in {"pulse", "contact", "dream", "bind-source"})
    if code == "tighten":
        from skeleton.organism.caps import adapt, trim_mesh
        from skeleton.organism.laws import clip_fat

        acted["adapt"] = adapt()
        acted["trim"] = trim_mesh(org.galaxy.mesh)
        acted["clip"] = {**clip_fat(org.galaxy.mesh), "persisted": 0}
    elif code == "hold":
        acted["held"] = 1
    elif code == "bind-source":
        from skeleton.social.seed import seed_field

        acted["seed"] = seed_field(org.galaxy)
    elif code == "dream":
        from skeleton.organism.sleep import cycle

        acted["sleep"] = cycle(org, neo=neo, force=True, cue=stimulus)
    elif code in {"pulse", "contact"}:
        from skeleton.organism.runtime import dispatch

        try:
            stim = _stimulus(org, stimulus.strip(), acted)
            walked = dispatch(org, stim, neo=neo)
        except Exception as exc:
            # Dispatch can already have written its earlier stages. Never replay it here.
            walked = {"ok": 0, "error": type(exc).__name__}
        rt = {key: walked[key] for key in (
            "ok", "error", "n", "ctx_n", "profile", "skip", "kernel_n", "reused", "ctx_reused"
        ) if key in walked}
        acted.update(think=walked.get("think", 0), loop_family=walked.get("loop_family", ""),
                     loop_run=walked.get("loop_run", ""))
        if "follow" in walked:
            acted["follow"] = walked["follow"]
        if not walked.get("ok", True):
            acted["step"] = {"skipped": "runtime-failed"}
            ok = False
        elif walked.get("reused") or walked.get("ctx_reused"):
            acted["step"] = {"skipped": "ctx-hit"}
        else:
            acted["step"] = org.step(stim, neo=neo)
            ok = bool(acted["step"].get("ok", True))
    else:
        acted.update(held=1, error="unknown-decision")
        ok = False
    return {
        "kind": "pulse",
        "ok": int(ok),
        "next": nxt,
        "acted": acted,
        "gov": gov,
        "runtime": rt,
        "G": round(org.G, 6),
        "stored_prose": 0,
    }


def pulse(org=None, *, neo=None, stimulus: str = "", persist: Optional[bool] = None) -> Dict[str, Any]:
    from skeleton.organism.organismer import live_organismer

    org = org if org is not None else live_organismer()
    if persist is None:
        return _execute(org, neo=neo, stimulus=stimulus)
    previous = org.persist_on
    try:
        org.persist_on = bool(persist)
        return _execute(org, neo=neo, stimulus=stimulus)
    finally:
        org.persist_on = previous
