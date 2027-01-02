"""Bounded stage-order and reward analysis of an original Dragon campaign."""
from __future__ import annotations

from hashlib import sha256
import json

from skeleton.ai.webcrawler.game_scale_campaign import (
    Campaign, HeroProgress, available_campaign_chapters, complete_campaign_chapter,
)
from skeleton.game.production_advanced_gates import audit_economy_integrity
from skeleton.game.production_quality import audit_asset_integrity, audit_world_graph


def review(campaign: Campaign, files: dict[str, bytes]) -> dict:
    """Replay every first-clear transition, deduplicating equivalent histories.

    A mask is the set of completed stages. The edges model progression after
    meeting stage objectives. They make no assertion about movement physics.
    """
    source = files["campaign.json"]
    stages = json.loads(source)["stages"]
    n = len(campaign.chapters)
    if not 3 <= n <= 7 or len(stages) != n:
        raise ValueError("unsupported relay size")
    finish = (1 << n) - 1
    source_id = sha256(source).hexdigest()
    index = {c.chapter_id: i for i, c in enumerate(campaign.chapters)}
    for i, (c, s) in enumerate(zip(campaign.chapters, stages)):
        if (c.chapter_id != s["code"] or c.experience_reward != s["reward"]
                or tuple(index[x] for x in c.prerequisites) != tuple(s["needs"])
                or json.loads(files[f"maps/{c.chapter_id}.json"]) != s["level"]
                or tuple(s["level"]["grid"]) != c.blueprint.grid):
            raise ValueError("stage export and campaign differ")

    reached = {0: HeroProgress()}
    states, edges, transactions = {}, [], []
    for mask in range(finish + 1):
        if mask not in reached:
            continue
        hero = reached[mask]
        available = [index[c.chapter_id] for c in available_campaign_chapters(campaign, hero)]
        expected = [i for i, s in enumerate(stages) if not mask & (1 << i)
                    and all(mask & (1 << dep) for dep in s["needs"])]
        if available != expected or (mask != finish and not available):
            raise ValueError("inconsistent stage unlocks")
        states[str(mask)] = dict(xp=hero.experience, rank=hero.level, points=hero.skill_points, choices=available)
        for i in available:
            target = mask | (1 << i)
            updated = complete_campaign_chapter(campaign, hero, stages[i]["code"])
            if reached.setdefault(target, updated) != updated:
                raise ValueError("rewards depend on stage order")
            edges.append({"from": str(mask), "to": str(target)})
            # Compare the offered stage reward against the actual hero delta
            # on this transition. Alternative routes are separate transactions.
            transactions.append(dict(
                id=f"clear.{mask}.{i}", replayed=True,
                entries=[dict(currency="xp", account="stage", amount=-stages[i]["reward"]),
                         dict(currency="xp", account="hero", amount=updated.experience - hero.experience)],
            ))

    manifest = [dict(path=name, bytes=len(raw), sha256=sha256(raw).hexdigest())
                for name, raw in sorted(files.items())]
    graph = dict(start="0", victory=str(finish), nodes=[dict(id=k) for k in states], edges=edges)
    checks = (audit_world_graph(graph), audit_asset_integrity(manifest),
              audit_economy_integrity(dict(source_sha256=source_id, currencies=["xp"],
                                           transactions=transactions, recipes=[])))
    if not all(check.passed for check in checks):
        raise ValueError("campaign export failed its progression, file or reward checks")

    # Targets always have larger masks. Count full orders without serializing
    # as many as 5,040 nearly identical permutations in every game.
    for key, state in reversed(states.items()):
        state["orders"] = 1 if int(key) == finish else sum(
            states[str(int(key) | (1 << i))]["orders"] for i in state["choices"]
        )
    return dict(schema="skeleton.dragon.arcade.review.v1", source_sha256=source_id,
                scope="Stage unlocks, XP and original source files. Test movement and combat in play.",
                manifest=manifest, checks=[c.as_dict() for c in checks],
                planner=dict(states=states, transitions=len(edges)))
