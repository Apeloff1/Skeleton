"""Original Dragon campaigns with matched browser maps and Godot 4 scenes."""
from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
from io import BytesIO
import json
import re
from types import SimpleNamespace
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

_THEMES = ("fantasy", "cyber", "desert", "ice", "forest", "space")
_COURSES = ("Beacon Pier", "East Foundry", "Mirror Grotto", "Prism Bridge",
            "Lantern Yard", "Moon Station", "Starfall Gate")


def options():
    return [
        ("style", "Stages", ("mixed", "platformer", "action", "exploration"), "mixed"),
        ("chapters", "Stage count", ("3", "5", "7"), "5"),
        ("path", "Unlock order", ("linear", "fork", "open"), "fork"),
        ("theme", "Palette", _THEMES, "cyber"),
        ("pickups", "Tokens per stage", ("4", "8", "12"), "8"),
        ("enemies", "Foes per stage", ("0", "2", "4", "6"), "2"),
        ("kit", "Starting kit", ("scout", "jumper", "guardian"), "scout"),
        ("seed", "Seed", (0, 99999), "84"),
    ]


def _encode(obj):
    return json.dumps(obj, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()


def _settings(fields):
    if type(fields) is not dict or set(fields) != {key for key, *_ in options()}:
        raise ValueError("expected complete Arcade settings")
    for key, _, values, _ in options():
        val = fields[key]
        if type(val) is not str or not (re.fullmatch(r"0|[1-9][0-9]{0,4}", val)
                                        if key == "seed" else val in values):
            raise ValueError("invalid Arcade " + key)
    return dict(fields)


def _needs(index, count, path):
    if path == "open" or index == 0:
        return ()
    if path == "linear":
        return (index-1,)
    # Two playable tracks converge at a finale. Even the three-stage
    # course has two different choices at the start.
    if index == count-1:
        return index-2, index-1
    return (index-2,) if index >= 2 else ()


def _stage(fields, index):
    from skeleton.ai.webcrawler.game_knowledge_design import resolve_mechanic_dependencies
    from skeleton.ai.webcrawler.game_scale_balancing import evaluate_game_balance
    from skeleton.ai.webcrawler.game_scale_studio import apply_studio_map, studio_map
    from skeleton.app.dragon_tools import _level

    genre = fields["style"]
    if genre == "mixed":
        genre = ("platformer", "action", "exploration")[index % 3]
    values = dict(title=_COURSES[index], genre=genre, theme=fields["theme"],
                  seed=int(fields["seed"]) + 101*index, pickups=int(fields["pickups"]),
                  enemies=int(fields["enemies"]), rooms=4 + index)
    # Only fixed local original parameters enter Dragon. No source, recommendation,
    # user-supplied path, feedback or externally claimed authorization is consulted.
    base, _ = _level(SimpleNamespace(**values), None)
    level_map = studio_map(base)
    apply_studio_map(base, _encode(level_map))
    kit = fields["kit"]
    physics = base.physics_dict()
    extra = ()
    if kit == "guardian":
        physics["max_lives"] += 2
    elif kit == "jumper":
        if genre == "exploration":
            physics["enemy_speed"] *= .65
        else:
            extra = ("double_jump",)
    else:
        physics["move_speed"] += .8
        if genre != "exploration":
            extra = ("dash",)
    mechanics = resolve_mechanic_dependencies((*base.mechanics, *extra))
    fingerprint = sha256(_encode([base.fingerprint, mechanics, physics])).hexdigest()
    adapted = replace(base, physics=tuple(sorted(physics.items())), mechanics=mechanics, fingerprint=fingerprint)
    balance = evaluate_game_balance(adapted)
    if (balance.missing_reachability or balance.route_tiles < 2 or
            balance.collectibles != values["pickups"] or
            sum(row.count("E") for row in adapted.grid) != values["enemies"]):
        raise ValueError("invalid Arcade stage")
    return adapted, level_map, {key: str(value) for key, value in values.items()}, balance


def _files(fields):
    from skeleton.ai.webcrawler.game_godot_export import compile_godot_project
    from skeleton.ai.webcrawler.game_scale_assets import generate_game_palette
    from skeleton.ai.webcrawler.game_scale_campaign import (
        Chapter, HeroProgress, available_campaign_chapters, complete_campaign_chapter,
        compose_game_campaign, plan_campaign_path,
    )
    from skeleton.app.arcade_player import browser, native
    from skeleton.app.arcade_review import review
    from skeleton.app.creator_design import document
    from skeleton.app.creator_desktop import DRAGON

    count = int(fields["chapters"])
    files = {"design.json": _encode(document("Arcade", fields))}
    chapters, stages = [], []
    for i in range(count):
        level, level_map, params, balance = _stage(fields, i)
        code = f"{i + 1:02d}"
        needs = _needs(i, count, fields["path"])
        reward = (i + 1) * 100
        chapters.append(Chapter(code, level, tuple(f"{n + 1:02d}" for n in needs), reward))
        project = dict(compile_godot_project(level).files)
        if i == 0:
            files.update(native(project))
        files[f"level-{i}.json"] = _encode(json.loads(project["level.json"]))
        files[f"maps/{code}.json"] = _encode(level_map)
        files[f"dragon/{code}.json"] = _encode(document(DRAGON, params))
        stages.append(dict(code=code, needs=needs, reward=reward, level=level_map,
                           physics=level.physics_dict(), mechanics=level.mechanics, seed=level.seed,
                           route=balance.route_tiles, seconds=balance.estimated_seconds))
    campaign = compose_game_campaign("Prism Relay", tuple(chapters))
    hero = HeroProgress()
    order = []
    for chapter in chapters:
        available = [row.chapter_id for row in available_campaign_chapters(campaign, hero)]
        hero = complete_campaign_chapter(campaign, hero, chapter.chapter_id)
        order.append(dict(available=available, stage=chapter.chapter_id, xp=hero.experience,
                          rank=hero.level, points=hero.skill_points))
    data = dict(schema="skeleton.dragon.arcade.v1", title=campaign.title, settings=fields, stages=stages,
                colors=generate_game_palette(int(fields["seed"]), theme=fields["theme"]),
                campaign=sha256(_encode([campaign.campaign_id, fields])).hexdigest())
    files["campaign.json"] = _encode(data)
    files["progression.json"] = _encode(dict(clear=order, finale=plan_campaign_path(campaign, chapters[-1].chapter_id)))
    report = review(campaign, files)
    files["review.json"] = _encode(report)
    files["index.html"] = browser(dict(data, planner=report["planner"]))
    files["README.txt"] = _GUIDE.encode()
    return files, hero, report["planner"]["states"]["0"]["orders"]


def build(fields):
    fields = _settings(fields)
    files, hero, orders = _files(fields)
    out = BytesIO()
    with ZipFile(out, "w") as archive:
        for name, data in sorted(files.items()):
            if not 0 < len(data) <= 1024*1024:
                raise ValueError("invalid Arcade file size")
            info = ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data, compress_type=ZIP_DEFLATED)
    if out.tell() > 512*1024:
        raise ValueError("Arcade project too large")
    return out.getvalue(), (
        f"Prism Relay   /   {fields['chapters']} {fields['style']} stages   /   {fields['path']} path\n"
        f"{fields['theme'].title()}   /   {fields['kit'].title()}   /   Seed {fields['seed']}\n\n"
        f"{fields['pickups']} tokens and {fields['enemies']} foes per stage. "
        f"Clear the relay for {hero.experience} XP and {hero.skill_points} upgrade points.\n\n"
        f"{orders:,} possible stage order{'s' if orders != 1 else ''}. Open Plan route for XP, "
        "upgrades and a map review. Test jumps and combat in play. "
        "Edit levels and export a new game in the browser. The ZIP includes a Godot 4 campaign."
    )


def standalone(payload):
    from skeleton.app.creator_design import replay

    return replay(payload, expected="Arcade")[2]


_GUIDE = """PRISM RELAY / Dragon Arcade

Open index.html in a modern browser. Select an available stage and reach
the glowing portal. Action stages also require tokens and defeated foes.
Move with WASD or the arrow keys. Space jumps in side view. J attacks.
Hold Shift to dash with Scout in side view. P pauses and R retries.
Jumper grants a second jump or slower foes in exploration. Guardian adds
two lives. Clearing stages earns XP once. Spend points between attempts.

Plan route lets you compare remaining stage orders, review hazards and
preview rank gains. Follow route changes the order of Next stage in this
browser session. It never awards a clear. Save plan downloads a separate
report for the current layouts. Load plan previews that order on the same
maps and skips stages you have since cleared. Choose Follow route to use it.
Loading a plan cannot grant XP or change upgrades. Save progress separately.
Grid steps assume four-way movement and
ignore combat, jump physics and objective detours. Test each stage in play.
The ZIP's review.json describes the original campaign and its source files.

Save progress downloads a local JSON checkpoint between stages. Load it
in the same campaign with the same maps. It is a local game save only.
Edit stage changes the selected grid. Map exports are compatible with
the matching Dragon template. Export HTML keeps the whole edited campaign
and the editor. Save the page before closing to keep your changes.
A connected tile route is not a guarantee that every edited jump is possible.

To continue a stage separately, use Open design in Skeleton Game Builder
with dragon/01.json and select the matching map from maps/01.json or the
level editor. Use the same number for both files. This creates an independent
Dragon level using its standard equipment. Review and accept its new plan.

For native play, import project.godot in Godot 4 and press F5. Use number
keys to change unlocked stages, Enter after winning to advance, R to retry.
Progress lasts for the open game. Browser edits, skills and progress files
are separate from the native project. Include *.json in Godot exports.
"""
