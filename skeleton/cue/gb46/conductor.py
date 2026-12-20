"""Conductor. Samples organs. Does not import all 2560 at once."""

from __future__ import annotations

from typing import Any

from skeleton.cue.gb46.caps import names
from skeleton.cue.gb46.cards import cue_card
from skeleton.cue.gb46.law import CAPABILITY_COUNT, HEAT_DROP
from skeleton.cue.gb46._dispatch import load_organ_module


class Conductor:
    def __init__(self) -> None:
        self.rows = names()
        if len(self.rows) != CAPABILITY_COUNT:
            raise RuntimeError("count")

    def load(self, module: str):
        return load_organ_module(module)

    def pulse_sample(self, step: int = 160) -> list[dict[str, Any]]:
        from skeleton.cue.gb46.caps.c0001_house_001 import CuePulse

        cards: list[dict[str, Any]] = []
        for cid, _family, module in self.rows[::step]:
            organ = self.load(module).Organ()
            pulse = CuePulse(
                generation=1,
                sequence=1,
                house="github",
                topic="forge",
                depth="r1",
                think="proof",
                obscure="mla",
                pointers=("ptr:axis", "ptr:house"),
                cool=True,
            )
            card = organ.family_gate(pulse)
            if card.get("stored_prose", 0) != 0:
                raise RuntimeError("stored_prose")
            card["id"] = cid
            cards.append(card)
            if organ.reverse() is None:
                raise RuntimeError("reverse")
        return cards

    def snapshot(self) -> dict[str, Any]:
        return cue_card("cue-batch", 1, "gb46-batch2560", {"count": len(self.rows), "heat_drop": HEAT_DROP})


def reference_cue(house: str, pointer_digest: str) -> dict[str, Any]:
    """Build a source-review key without sending a URL or prose to the organ."""
    import re
    from skeleton.app.capability_index import load_capability
    from skeleton.cue.fold import fold
    from skeleton.cue.law import VOCAB

    if type(house) is not str or house not in VOCAB["house"]:
        raise ValueError("unknown cue house")
    if type(pointer_digest) is not str or not re.fullmatch("[a-f0-9]{64}", pointer_digest):
        raise ValueError("invalid cue pointer")
    ordinal = 1 + int(pointer_digest[:16], 16) % CAPABILITY_COUNT
    module = load_capability("skeleton.cue.gb46.caps", ordinal)
    # A first-pass check of the original document, implementation or archive.
    # The axis values are fixed by the adapter, never parsed from a prompt.
    topic, think = {
        "arxiv": ("plan", "proof"),
        "github": ("forge", "how"),
        "x": ("loop", "why"),
        "xarchive": ("loop", "proof"),
        "archive": ("plan", "proof"),
    }[house]
    pulse = module.CuePulse(1, 1, house, topic, "r1", think, VOCAB["obscure"][0],
                            pointers=(pointer_digest,))
    organ = module.Organ()
    card = organ.family_gate(pulse)
    record = organ.reverse()
    if (card.get("hit") != 1 or card.get("stored_prose") != 0 or card.get("house") != house
            or not record or record["ptr"] != [pointer_digest] or record["digest"] != card["digest"]):
        raise ValueError("rejected source review cue")
    route = fold([card["house"], card["topic"], pulse.depth, pulse.think, pulse.obscure])
    return {"route": route["id"], "id": card["id"], "digest": card["digest"], "stored_prose": 0}
