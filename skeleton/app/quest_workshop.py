"""Lanternwake, an offline branching adventure for the Jeeves Quest workshop."""
from __future__ import annotations

from io import BytesIO
import json
import random
import re
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


_REALMS = {
    "glacier": ("Frostglass", "the last blue glacier", "Ice moths sting the lanterns."),
    "orchard": ("Linden Vale", "the apricot terraces", "Yellow leaves race the sails."),
    "dunes": ("Kestrel", "the red salt dunes", "Sand rattles in the compass bowl."),
    "volcano": ("Embermere", "the fire mountains", "Ash settles on the lifelines."),
}
_COLORS = {
    "sunrise": ["#241940", "#dc6572", "#ffd77f", "#402249", "#fbb880"],
    "polar": ["#111c42", "#228998", "#b4f6ce", "#102340", "#6feac9"],
    "twilight": ["#151739", "#8365b6", "#ffac96", "#272046", "#dcb7ff"],
    "copper": ["#3d1e31", "#c85026", "#ffca66", "#461f29", "#ffd381"],
}
_LENGTHS = {"short": 4, "full": 6, "saga": 8}
_ROLES = {"pilot": "Wind reader", "engineer": "Skywright", "botanist": "Seed keeper"}
_CARGOS = {
    "oil": ("lamp oil", 4, 0, 0),
    "tools": ("copper tools", 1, 9, 0),
    "seeds": ("heirloom seeds", 1, 0, 9),
}
_ENDINGS = {
    "harbor": ("The high harbor", "The keel finds its mooring. At last the dock families have a street with a name."),
    "fleet": ("The thousand sails", "The dock crews split the city into a fleet. Its little lights scatter like pollen."),
    "gardens": ("The hanging gardens", "Roots curl around the peak. Fruit falls into the hands of the climbers below."),
    "beacon": ("The wandering beacon", "You send seeds down on silk parachutes. Each new garden marks the city's trail."),
}
# Each answer earns an ally's trust, and either burns fuel or recovers it.
# The two statements after each answer form the journal and the next scene's opening.
_OPEN = ("tether", "A single towline", "Rue",
         "Our city is breaking loose. I can lash one quarter to your ship. Which do you take first?",
         ("docks", "Secure the floating docks", "The pilots run out across the swaying planks.", "rue", "pilot", -1),
         ("trees", "Secure the nursery", "The orchard children tie ribbons to the last tree.", "ivo", "botanist", -1))
_EVENTS = (
    ("mill", "The silent mill", "Ivo",
     "The mill has seized. I can press oil from our winter stores, or you can try your luck with the gears.",
     ("press", "Press the winter crop", "Ivo fills three flasks. The flour sacks sit empty.", "ivo", "botanist", 3),
     ("gears", "Mend the mill", "A brass tooth clicks into place. The bakers sound their bells.", "rue", "engineer", -2)),
    ("whale", "The cloud whale", "Rue",
     "There is a white calf tangled in the rigging. Her mother is close enough to carry us in her wake.",
     ("follow", "Free her and ride the wake", "The mother lifts you on a column of warm air.", "rue", "pilot", 2),
     ("escort", "Guide her through the pass", "The calf sings all the way to open sky.", "ivo", "botanist", -1)),
    ("forge", "A bell for the fog", "Rue",
     "The fog has swallowed our scouts. We can burn a flare or turn the old anchor into a signal bell.",
     ("bell", "Forge a signal bell", "Three notes ring back from the mist. Everyone is accounted for.", "rue", "engineer", -2),
     ("flare", "Light a green flare", "Five returning gliders write arcs of green in the dark.", "ivo", "pilot", -1)),
    ("ferry", "The empty ferry", "Ivo",
     "No crew, no passengers. Only crates of letters and a full tank. The ferry is drifting towards a waterfall.",
     ("oil", "Salvage fuel", "The tank is full. Rue watches the last letters turn to spray.", "rue", "engineer", 4),
     ("post", "Deliver the letters", "Every window fills with faces as Ivo calls the names.", "ivo", "pilot", -2)),
    ("rain", "The upside-down rain", "Ivo",
     "Drops are rising off the rooftops. Catch them for the saplings or follow the updraft to the high road?",
     ("water", "Rig a rain net", "Water shines in the leaves. A girl hands you the first pear.", "ivo", "botanist", -1),
     ("sail", "Catch the updraft", "Rue cuts the engines. For one hour you sail in silence.", "rue", "pilot", 3)),
    ("glass", "A lighthouse in a bottle", "Rue",
     "This prism concentrates daylight into a spark. Should we feed it to the boiler or hang it in the glasshouse?",
     ("prism", "Charge the boiler", "The boiler starts up without a drop of oil.", "rue", "engineer", 3),
     ("grow", "Warm the saplings", "Hundreds of pale flowers open at once.", "ivo", "botanist", -1)),
)
_FINAL = ("anchor", "The last mooring", "Ivo",
          "There is a bare peak just ahead. The chains will hold us there forever. Shall I drop them?",
          ("stay", "Drop the anchor", "The chain takes the strain and the horizon stops moving.", "ivo", "engineer", -1),
          ("fly", "Cut the chains", "You leave the peak astern. A new wind fills the sails.", "rue", "pilot", 1))


def options() -> list:
    return [
        ("realm", "Homeland", tuple(_REALMS), "orchard"),
        ("role", "Crew role", tuple(_ROLES), "pilot"),
        ("cargo", "Starting cargo", tuple(_CARGOS), "oil"),
        ("length", "Voyage length", tuple(_LENGTHS), "full"),
        ("difficulty", "Fuel budget", ("gentle", "normal", "storm"), "normal"),
        ("objective", "Target ending", ("free", *_ENDINGS), "free"),
        ("palette", "Sky palette", tuple(_COLORS), "sunrise"),
        ("seed", "Seed", (0, 99999), "84"),
    ]


def _validate(fields):
    if type(fields) is not dict or set(fields) != {k for k, *_ in options()}:
        raise ValueError("complete Quest settings required")
    for k, _, choices, _ in options():
        value = fields[k]
        if type(value) is not str or not (re.fullmatch(r"0|[1-9][0-9]{0,4}", value)
                                         if k == "seed" else value in choices):
            raise ValueError("invalid Quest " + k)


def _story(fields):
    rng = random.Random(int(fields["seed"]))
    place, land, weather = _REALMS[fields["realm"]]
    cargo, fuel, rue, ivo = _CARGOS[fields["cargo"]]
    fuel += {"gentle": 8, "normal": 4, "storm": 1}[fields["difficulty"]]
    order = [_OPEN, *rng.sample(_EVENTS, _LENGTHS[fields["length"]] - 2), _FINAL]
    chapters, stages = [], []
    for key, title, speaker, text, *answers in order:
        if key == "tether":
            text = f"Above {land}, {weather[0].lower() + weather[1:]} {text}"
        if stages and key != "anchor":
            rng.shuffle(answers)
        choices = []
        for code, label, effect, ally, skill, oil in answers:
            trained = fields["role"] == skill
            choices.append(dict(id=code, label=label, result=effect, ally=ally,
                                trust=12 if trained else 8, fuel=oil + int(trained), trained=trained))
        chapters.append(dict(id=key, name=title, speaker=speaker, line=text, answers=choices))
        stages.append({
            "id": key, "prerequisites": [stages[-1]["id"]] if stages else [],
            "alternatives": [a["id"] for a in choices], "reward": "chapter_" + key,
            "choice_effects": {a["id"]: [f"choice:{key}:{a['id']}"] for a in choices},
        })
    endings = [{"id": key, "requires": [f"choice:tether:{first}", f"choice:anchor:{last}"]}
               for key, first, last in (("harbor", "docks", "stay"), ("fleet", "docks", "fly"),
                                        ("gardens", "trees", "stay"), ("beacon", "trees", "fly"))]
    story = dict(settings=fields, title="Lanternwake", city=place, role=_ROLES[fields["role"]],
                 cargo=cargo, start=dict(rue=rue, ivo=ivo, fuel=fuel), chapters=chapters,
                 endings={k: dict(name=name, line=line) for k, (name, line) in _ENDINGS.items()},
                 colors=_COLORS[fields["palette"]])
    identity = dict(project_id="lanternwake_" + fields["seed"], release_certified=False)
    docs = {"quest": dict(**identity, stage_graph=stages),
            "narrative": dict(**identity, endings=endings, story=story)}
    return story, docs


def _compile(story, docs):
    """Check every terminal route. Generate reviewable drafts for one representative route."""
    from skeleton.ai.game_builder.jeeves_app_capabilities import CapabilityRegistry
    from skeleton.ai.game_builder.studio_quest_branch_jeeves import register_quest_branch_review_tools
    from skeleton.ai.game_builder.studio_quest_branch_review import render_quest_branch_editor_html
    from skeleton.ai.game_builder.studio_quest_cause_editor import render_quest_cause_editor
    from skeleton.ai.game_builder.studio_quest_cause_trace import PROMPT as causes
    from skeleton.ai.game_builder.studio_quest_cause_trace_jeeves import register_quest_cause_tools
    from skeleton.ai.game_builder.studio_quest_chronology import PROMPT as timing, render_quest_chronology_editor
    from skeleton.ai.game_builder.studio_quest_chronology_jeeves import register_quest_chronology_tools
    from skeleton.ai.game_builder.studio_quest_dialogue import render_quest_dialogue_editor_html
    from skeleton.ai.game_builder.studio_quest_dialogue_jeeves import register_quest_dialogue_tools
    from skeleton.ai.game_builder.studio_quest_ending_coverage import compile_ending_coverage
    from skeleton.ai.game_builder.studio_quest_npc_jeeves import register_quest_npc_relationship_tools
    from skeleton.ai.game_builder.studio_quest_npc_relationships import render_npc_relationship_editor_html
    from skeleton.ai.game_builder.studio_quest_softlock_audit import compile_quest_softlock_audit

    registry = CapabilityRegistry()
    branch = register_quest_branch_review_tools(registry, docs)
    actors = register_quest_npc_relationship_tools(registry, docs)
    register_quest_chronology_tools(registry, docs)
    register_quest_cause_tools(registry, docs)
    lease = dict(expected_source_digest=branch["source_digest"],
                 expected_initial_session_digest=branch["initial_session_digest"])
    search = dict(initial_actions=[], target_endings=list(_ENDINGS), max_states=512,
                  max_depth=len(story["chapters"]))
    coverage = compile_ending_coverage(docs, search, authorized=True, **lease)
    audit = compile_quest_softlock_audit(docs, search, authorized=True, **lease)
    if not coverage["coverage_complete"] or audit["status"] != "no_softlock_in_exhaustive_search":
        raise ValueError("unreachable Quest ending")
    witnesses = {w["ending_id"]: w["actions"] for w in coverage["witnesses"]}
    target = story["settings"]["objective"]
    if target == "free":
        target = "harbor"
    left = witnesses[target]
    right = witnesses[{"harbor": "fleet", "fleet": "harbor", "gardens": "beacon", "beacon": "gardens"}[target]]

    def invoke(tool, **args):
        return registry.execute("studio_quest_" + tool, dict(**lease, **args),
                                authorized=True, dry_run=False)

    comparison = invoke("branch_propose", prompt=branch["prompt"], left_actions=left,
                        right_actions=right, target_ending=target)
    delta = invoke("branch_compile", plan=comparison)
    plan = invoke("npc_propose", prompt=actors["prompt"], actions=left,
                  target_ending=target, actors=["rue", "ivo"])
    for actor in plan["actors"]:
        actor.update(name=actor["id"].title(), initial_trust=story["start"][actor["id"]])
    by_key = {chapter["id"]: chapter for chapter in story["chapters"]}
    for chapter in story["chapters"]:
        for option in chapter["answers"]:
            plan["effects"].append(dict(stage_id=chapter["id"], choice=option["id"], actor_id=option["ally"],
                                        delta=option["trust"], reason=option["result"], reviewed=False))
    npc = invoke("npc_compile", plan=plan)
    lines = register_quest_dialogue_tools(registry, docs, npc)
    dialogue = invoke("dialogue_propose", prompt=lines["prompt"])
    for line in dialogue["lines"]:
        stage = by_key[line["stage_id"]]
        line.update(speaker=stage["speaker"].lower(), text=stage["line"])
    script = invoke("dialogue_compile", plan=dialogue)
    chronology = invoke("chronology_proposal", prompt=timing, actions=left)
    for row in chronology["rows"]:
        row["note"] = by_key[row["stage_id"]]["name"]
    cause = invoke("cause_proposal", prompt=causes, actions=left)
    if (len({x["session_digest"] for x in (script, npc, chronology)} |
            {cause["final_session_digest"], delta["left_session_digest"]}) != 1
            or not delta["selected_target_eligible"]):
        raise ValueError("Quest branch session mismatch")
    reviews = {
        "review/compare.html": render_quest_branch_editor_html(docs, delta, authorized=True),
        "review/chronology.html": render_quest_chronology_editor(docs, chronology, authorized=True),
        "review/causes.html": render_quest_cause_editor(docs, cause, authorized=True),
        "review/crew.html": render_npc_relationship_editor_html(docs, npc, authorized=True),
        "review/dialogue.html": render_quest_dialogue_editor_html(docs, npc, script, authorized=True),
    }
    records = dict(coverage=coverage, softlocks=audit, comparison=delta, crew=npc, dialogue=script,
                   chronology=chronology, causes=cause)
    return records, reviews


_GUIDE = """LANTERNWAKE
Extract the whole project. Open index.html in a current browser to play or edit.
Choose answers with 1 and 2. U rewinds one decision, R starts over. Every path
has an ending. Keep fuel high and earn both crew members' trust for more points.
A role match adds one fuel and four trust to a decision. Each missing fuel point
means a rescue and costs 10 points. Your first and last choices decide the ending.

Use Edit script to rewrite the title, dialogue, choices, responses or endings.
Save story keeps edits and the current path as JSON. Open story restores this
file with the same template. Export HTML creates a new browser edition.
Text edits leave the original logic, review records and Godot project unchanged.

For Godot 4, import project.godot and press F5. Include game.json in exports.
The native game uses the same choices, outcomes and scoring as the browser.
design.json restores generation settings in Skeleton. quest.json is the canonical
authored graph. proof.json includes one replay for each ending, the exhaustive
softlock search and a sample branch comparison. Its five companion editors in
review/ let writers examine this sample and export draft plans for separate
review. These drafts carry no authority to change game state or certify a release.
"""


def build(fields: dict[str, str]) -> tuple[bytes, str]:
    from skeleton.app.creator_design import document
    from skeleton.app.quest_player import browser
    from skeleton.app.quest_native import GODOT, PROJECT, SCENE

    _validate(fields)
    fields = {key: fields[key] for key, *_ in options()}
    story, docs = _story(fields)
    proof, files = _compile(story, docs)
    game = dict(story, source=proof["coverage"]["source_digest"],
                routes=docs["narrative"]["endings"])
    files.update({"PLAY.txt": _GUIDE.encode(), "index.html": browser(game), "project.godot": PROJECT.encode(),
                  "main.tscn": SCENE.encode(), "main.gd": GODOT.encode()})
    for key, data in (("design", document("Quest", fields)), ("game", game), ("proof", proof), ("quest", docs)):
        files[key + ".json"] = json.dumps(data, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    output = BytesIO()
    with ZipFile(output, "w") as bundle:
        for name, data in sorted(files.items()):
            entry = ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            bundle.writestr(entry, data, compress_type=ZIP_DEFLATED)
    count = len(game["chapters"])
    summary = (
        f"Lanternwake   /   {game['city']}   /   {game['role']}\n"
        f"{count} chapters, {2**count} routes and four endings\n"
        f"{proof['softlocks']['expanded_states']} states checked. Every ending is reachable.\n\n"
        "Choose your crew, manage fuel and guide a drifting city. Edit the dialogue in your browser. "
        "The ZIP includes the web game, Godot project and five tools for reviewing your story."
    )
    return output.getvalue(), summary


def standalone(payload: bytes) -> bytes:
    from skeleton.app.creator_design import replay

    return replay(payload, expected="Quest")[2]
