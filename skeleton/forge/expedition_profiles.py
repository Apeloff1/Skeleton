"""Compile a one-use expedition choice for the playable Forge scene.

Run one local simulation from each authored family. Scenario receipts are
fictional game data, never persistent economy, player progress or approval.
The brief can prefer a profile by words, but cannot supply a module or path.
"""
from __future__ import annotations

import hashlib
from importlib import import_module
from importlib.resources import files
import json
import re
from types import MappingProxyType
from typing import Any, Mapping

# Family -> (scenario identity, ordered command list). The profiles below
# are the only loaders. The package data cannot extend this allowlist.
_SCENARIOS = {
    "canon_custody_v1": ("policy", "commands"),
    "dialogue_sessions_v1": ("id", "steps"),
    "faction_governance_v1": ("policy_id", "commands"),
    "game_mechanics_v2": ("name", "events"),
    "market_exchanges_v1": ("id", "commands"),
    "npc_behaviors_v1": ("identity", "events"),
    "production_pipelines_v1": ("recipe", "commands"),
    "questflows_v1": ("quest_id", "happy_path"),
    "route_planners_v1": ("id", "requests"),
    "world_events_v1": ("id", "commands"),
}


def _choose(family: str, brief: str, spec_id: str) -> str:
    # Exact phrases take precedence, followed by shared words. Resolve ties
    # with the locked design identity, independently for each family.
    terms = re.findall("[a-z0-9]+", brief[:4000].lower())
    phrase = " " + " ".join(terms) + " "
    keywords = set(terms)

    def weight(name: str) -> tuple[bool, int]:
        exact = " " + name.replace("_", " ") + " " in phrase
        return exact, len(keywords.intersection(name.split("_")))

    ranked = {name: weight(name) for name in _PROFILES[family]}
    best = max(ranked.values())
    pool = [name for name, score in ranked.items() if score == best]
    seed = hashlib.sha256(f"{spec_id}/{family}".encode()).digest()
    return pool[int.from_bytes(seed[:4], "big") % len(pool)]


def _read(folder, name: str) -> dict:
    with folder.joinpath(name).open("rb") as stream:
        raw = stream.read(8193)
    if len(raw) > 8192:
        raise ValueError("Forge expedition input exceeded size budget")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Expected an expedition object")
    return data


def _simulate(family: str, name: str, pressure: int) -> dict:
    # Resolve the fixed loader before accessing any files. Both inputs are
    # checked against its identity and command shape. The Python policy
    # validates values, order and state transitions, including its own limits.
    policy = _PROFILES[family][name]()
    folder = files("skeleton.forge").joinpath(family)
    scenario = _read(folder.joinpath("scenarios"), name + ".json")
    contract = _read(folder.joinpath("contracts"), name + ".schema.json")
    identity, steps = _SCENARIOS[family]
    if family == "dialogue_sessions_v1" and "steps" not in scenario:
        steps = "commands"  # Versioned dialogues use the command schema.
    commands = scenario[steps]
    if (policy.__name__ != f"skeleton.forge.{family}.{name}"
            or scenario[identity] != name or contract["additionalProperties"] is not False
            or not isinstance(commands, list) or not 1 <= len(commands) <= 16
            or not all(isinstance(row, dict) and set(row) == set(contract["required"]) for row in commands)):
        raise ValueError(f"Expedition profile mismatch in {family}")
    if family == "route_planners_v1":
        request = dict(commands[0], blocked=tuple(commands[0]["blocked"]))
        # A convoy avoids danger. A courier takes the most energy-efficient
        # shortcut without the safehouse, under the same travel budgets.
        routes = {}
        for role, weights in (("convoy", (1, 30, 1)), ("courier", (4, 0, 6))):
            request.update(zip(("distance_weight", "danger_weight", "energy_weight"), weights))
            if role == "courier":
                request["blocked"] = ("safehouse",)
            trip = policy.plan(**request)
            if not policy.validate_route(trip, request["blocked"], expected_weights=weights):
                raise ValueError("Expedition route unavailable")
            routes[role] = {"via": list(trip.nodes), "energy": trip.energy, "danger": trip.danger}
        return routes
    if family == "world_events_v1":
        commands[1]["intensity"] = pressure
        state, receipts = policy.replay(commands, initial=policy.State(**scenario["initial"]))
    else:
        state, receipts = policy.replay(commands)
    if len(receipts) != len(commands) or not all(row.accepted for row in receipts):
        raise ValueError(f"Expedition simulation rejected in {family}")
    if family == "game_mechanics_v2":
        return policy.assess(state)
    if family == "questflows_v1":
        return policy.inspect(state)
    return policy.snapshot(state)


def expedition(spec: Mapping[str, Any], gameplay: Mapping[str, Any]) -> dict:
    """One support offer and one risk/reward offer for the current design."""
    pressure = {"easy": 0, "normal": 2, "hard": 5}[gameplay["difficulty"]]
    brief = str(spec.get("brief") or spec.get("fantasy") or spec["genre"])
    selected = {key: _choose(key, brief, str(spec["spec_id"])) for key in _SCENARIOS}
    simulation = {key: _simulate(key, value, pressure) for key, value in selected.items()}
    crew = simulation["npc_behaviors_v1"]
    supplies = simulation["production_pipelines_v1"]
    market = simulation["market_exchanges_v1"]
    conversation = simulation["dialogue_sessions_v1"]
    council = simulation["faction_governance_v1"]
    quest = simulation["questflows_v1"]
    canon = simulation["canon_custody_v1"]
    event = simulation["world_events_v1"]
    reserve = simulation["game_mechanics_v2"]
    routes = simulation["route_planners_v1"]
    if (council["phase"] != "approved" or quest["status"] != "completed"
            or supplies["status"] != "completed" or conversation["status"] != "resolved"
            or not canon["record_count"]):
        raise ValueError("Incomplete expedition plan")
    # Convoy aid depends on the supplies left after travel and the standing
    # of the local guide. Courier rewards cover health spent plus the bounty.
    standing = conversation["rapport"] if "rapport" in conversation else conversation["trust"]
    trust = crew["trust"] + standing + council["yes"]
    provisions = supplies["products"] + market["holdings"] + reserve["value"] // 10
    healing = 16 + provisions + trust // 10 - routes["convoy"]["energy"] // 4
    toll = 4 + event["severity"] + routes["courier"]["danger"] + pressure
    bounty = 20 * len(quest["grants"]) + 10 * canon["record_count"] + market["buy_unit_price"]
    return {
        "schema": "skeleton.forge.expedition.v1",
        "profiles": selected,
        "guide": crew["role"].replace("_", " ").title(),
        "cargo": market["commodity"].replace("_", " "),
        "event": event["world_event"].split("_", 1)[-1].replace("_", " ").title(),
        "convoy": {**routes["convoy"], "healing": max(10, min(45, healing))},
        "courier": {**routes["courier"], "cost": toll, "win_bonus": toll * 10 + bounty},
    }


# Keep the imports literal and lazy. A build loads ten policies, independent
# of the number of installed profiles. Tests reconcile each name and dataset.
_PROFILES = MappingProxyType({
    "canon_custody_v1": MappingProxyType({
        "artifacts_consumption_history": lambda: import_module("skeleton.forge.canon_custody_v1.artifacts_consumption_history"),
        "artifacts_ownership_chain": lambda: import_module("skeleton.forge.canon_custody_v1.artifacts_ownership_chain"),
        "artifacts_recovery_record": lambda: import_module("skeleton.forge.canon_custody_v1.artifacts_recovery_record"),
        "artifacts_unique_relic": lambda: import_module("skeleton.forge.canon_custody_v1.artifacts_unique_relic"),
        "artifacts_upgrade_provenance": lambda: import_module("skeleton.forge.canon_custody_v1.artifacts_upgrade_provenance"),
        "characters_identity_custody": lambda: import_module("skeleton.forge.canon_custody_v1.characters_identity_custody"),
        "characters_injury_persistence": lambda: import_module("skeleton.forge.canon_custody_v1.characters_injury_persistence"),
        "characters_knowledge_boundary": lambda: import_module("skeleton.forge.canon_custody_v1.characters_knowledge_boundary"),
        "characters_motivation_chain": lambda: import_module("skeleton.forge.canon_custody_v1.characters_motivation_chain"),
        "characters_relationship_history": lambda: import_module("skeleton.forge.canon_custody_v1.characters_relationship_history"),
        "chronology_age_progression": lambda: import_module("skeleton.forge.canon_custody_v1.chronology_age_progression"),
        "chronology_era_transition": lambda: import_module("skeleton.forge.canon_custody_v1.chronology_era_transition"),
        "chronology_flashback_anchor": lambda: import_module("skeleton.forge.canon_custody_v1.chronology_flashback_anchor"),
        "chronology_season_cycle": lambda: import_module("skeleton.forge.canon_custody_v1.chronology_season_cycle"),
        "chronology_timeline_order": lambda: import_module("skeleton.forge.canon_custody_v1.chronology_timeline_order"),
        "dialogue_disclosure_timing": lambda: import_module("skeleton.forge.canon_custody_v1.dialogue_disclosure_timing"),
        "dialogue_promise_tracking": lambda: import_module("skeleton.forge.canon_custody_v1.dialogue_promise_tracking"),
        "dialogue_revelation_guard": lambda: import_module("skeleton.forge.canon_custody_v1.dialogue_revelation_guard"),
        "dialogue_rumor_source": lambda: import_module("skeleton.forge.canon_custody_v1.dialogue_rumor_source"),
        "dialogue_speaker_turn": lambda: import_module("skeleton.forge.canon_custody_v1.dialogue_speaker_turn"),
        "economy_contract_completion": lambda: import_module("skeleton.forge.canon_custody_v1.economy_contract_completion"),
        "economy_currency_provenance": lambda: import_module("skeleton.forge.canon_custody_v1.economy_currency_provenance"),
        "economy_inventory_conservation": lambda: import_module("skeleton.forge.canon_custody_v1.economy_inventory_conservation"),
        "economy_market_revision": lambda: import_module("skeleton.forge.canon_custody_v1.economy_market_revision"),
        "economy_trade_receipt": lambda: import_module("skeleton.forge.canon_custody_v1.economy_trade_receipt"),
        "endings_canon_snapshot": lambda: import_module("skeleton.forge.canon_custody_v1.endings_canon_snapshot"),
        "endings_choice_consequence": lambda: import_module("skeleton.forge.canon_custody_v1.endings_choice_consequence"),
        "endings_ending_eligibility": lambda: import_module("skeleton.forge.canon_custody_v1.endings_ending_eligibility"),
        "endings_postgame_memory": lambda: import_module("skeleton.forge.canon_custody_v1.endings_postgame_memory"),
        "endings_unresolved_thread": lambda: import_module("skeleton.forge.canon_custody_v1.endings_unresolved_thread"),
        "factions_allegiance_change": lambda: import_module("skeleton.forge.canon_custody_v1.factions_allegiance_change"),
        "factions_leadership_succession": lambda: import_module("skeleton.forge.canon_custody_v1.factions_leadership_succession"),
        "factions_reputation_history": lambda: import_module("skeleton.forge.canon_custody_v1.factions_reputation_history"),
        "factions_resource_claim": lambda: import_module("skeleton.forge.canon_custody_v1.factions_resource_claim"),
        "factions_treaty_duration": lambda: import_module("skeleton.forge.canon_custody_v1.factions_treaty_duration"),
        "quests_branch_lock": lambda: import_module("skeleton.forge.canon_custody_v1.quests_branch_lock"),
        "quests_epilogue_dependency": lambda: import_module("skeleton.forge.canon_custody_v1.quests_epilogue_dependency"),
        "quests_objective_order": lambda: import_module("skeleton.forge.canon_custody_v1.quests_objective_order"),
        "quests_prerequisite_chain": lambda: import_module("skeleton.forge.canon_custody_v1.quests_prerequisite_chain"),
        "quests_reward_once": lambda: import_module("skeleton.forge.canon_custody_v1.quests_reward_once"),
        "regions_biome_transition": lambda: import_module("skeleton.forge.canon_custody_v1.regions_biome_transition"),
        "regions_border_access": lambda: import_module("skeleton.forge.canon_custody_v1.regions_border_access"),
        "regions_location_occupancy": lambda: import_module("skeleton.forge.canon_custody_v1.regions_location_occupancy"),
        "regions_site_discovery": lambda: import_module("skeleton.forge.canon_custody_v1.regions_site_discovery"),
        "regions_travel_time": lambda: import_module("skeleton.forge.canon_custody_v1.regions_travel_time"),
        "worlds_crossworld_inventory": lambda: import_module("skeleton.forge.canon_custody_v1.worlds_crossworld_inventory"),
        "worlds_instance_binding": lambda: import_module("skeleton.forge.canon_custody_v1.worlds_instance_binding"),
        "worlds_parallel_timeline": lambda: import_module("skeleton.forge.canon_custody_v1.worlds_parallel_timeline"),
        "worlds_portal_causality": lambda: import_module("skeleton.forge.canon_custody_v1.worlds_portal_causality"),
        "worlds_world_merge": lambda: import_module("skeleton.forge.canon_custody_v1.worlds_world_merge"),
    }),
    "dialogue_sessions_v1": MappingProxyType({
        "academy_evaluation": lambda: import_module("skeleton.forge.dialogue_sessions_v1.academy_evaluation"),
        "academy_graduation": lambda: import_module("skeleton.forge.dialogue_sessions_v1.academy_graduation"),
        "academy_lecture": lambda: import_module("skeleton.forge.dialogue_sessions_v1.academy_lecture"),
        "academy_mentorship": lambda: import_module("skeleton.forge.dialogue_sessions_v1.academy_mentorship"),
        "academy_tutorial": lambda: import_module("skeleton.forge.dialogue_sessions_v1.academy_tutorial"),
        "civic_appeal": lambda: import_module("skeleton.forge.dialogue_sessions_v1.civic_appeal"),
        "civic_assembly": lambda: import_module("skeleton.forge.dialogue_sessions_v1.civic_assembly"),
        "civic_conciliation": lambda: import_module("skeleton.forge.dialogue_sessions_v1.civic_conciliation"),
        "civic_hearing": lambda: import_module("skeleton.forge.dialogue_sessions_v1.civic_hearing"),
        "civic_petition": lambda: import_module("skeleton.forge.dialogue_sessions_v1.civic_petition"),
        "commerce_contract": lambda: import_module("skeleton.forge.dialogue_sessions_v1.commerce_contract"),
        "commerce_delivery": lambda: import_module("skeleton.forge.dialogue_sessions_v1.commerce_delivery"),
        "commerce_dispute": lambda: import_module("skeleton.forge.dialogue_sessions_v1.commerce_dispute"),
        "commerce_negotiation": lambda: import_module("skeleton.forge.dialogue_sessions_v1.commerce_negotiation"),
        "commerce_offer": lambda: import_module("skeleton.forge.dialogue_sessions_v1.commerce_offer"),
        "companions_farewell": lambda: import_module("skeleton.forge.dialogue_sessions_v1.companions_farewell"),
        "companions_friendship": lambda: import_module("skeleton.forge.dialogue_sessions_v1.companions_friendship"),
        "companions_mentoring": lambda: import_module("skeleton.forge.dialogue_sessions_v1.companions_mentoring"),
        "companions_promise": lambda: import_module("skeleton.forge.dialogue_sessions_v1.companions_promise"),
        "companions_rescue": lambda: import_module("skeleton.forge.dialogue_sessions_v1.companions_rescue"),
        "council_arbitration": lambda: import_module("skeleton.forge.dialogue_sessions_v1.council_arbitration"),
        "council_deliberation": lambda: import_module("skeleton.forge.dialogue_sessions_v1.council_deliberation"),
        "council_election": lambda: import_module("skeleton.forge.dialogue_sessions_v1.council_election"),
        "council_proposal": lambda: import_module("skeleton.forge.dialogue_sessions_v1.council_proposal"),
        "council_ratification": lambda: import_module("skeleton.forge.dialogue_sessions_v1.council_ratification"),
        "epilogue_homecoming": lambda: import_module("skeleton.forge.dialogue_sessions_v1.epilogue_homecoming"),
        "epilogue_legacy": lambda: import_module("skeleton.forge.dialogue_sessions_v1.epilogue_legacy"),
        "epilogue_reconciliation": lambda: import_module("skeleton.forge.dialogue_sessions_v1.epilogue_reconciliation"),
        "epilogue_recovery": lambda: import_module("skeleton.forge.dialogue_sessions_v1.epilogue_recovery"),
        "epilogue_reflection": lambda: import_module("skeleton.forge.dialogue_sessions_v1.epilogue_reflection"),
        "expedition_briefing": lambda: import_module("skeleton.forge.dialogue_sessions_v1.expedition_briefing"),
        "expedition_debrief": lambda: import_module("skeleton.forge.dialogue_sessions_v1.expedition_debrief"),
        "expedition_discovery": lambda: import_module("skeleton.forge.dialogue_sessions_v1.expedition_discovery"),
        "expedition_encounter": lambda: import_module("skeleton.forge.dialogue_sessions_v1.expedition_encounter"),
        "expedition_navigation": lambda: import_module("skeleton.forge.dialogue_sessions_v1.expedition_navigation"),
        "exploration_guardian": lambda: import_module("skeleton.forge.dialogue_sessions_v1.exploration_guardian"),
        "exploration_guide": lambda: import_module("skeleton.forge.dialogue_sessions_v1.exploration_guide"),
        "exploration_historian": lambda: import_module("skeleton.forge.dialogue_sessions_v1.exploration_historian"),
        "exploration_mapmaker": lambda: import_module("skeleton.forge.dialogue_sessions_v1.exploration_mapmaker"),
        "exploration_ranger": lambda: import_module("skeleton.forge.dialogue_sessions_v1.exploration_ranger"),
        "factions_alliance": lambda: import_module("skeleton.forge.dialogue_sessions_v1.factions_alliance"),
        "factions_council": lambda: import_module("skeleton.forge.dialogue_sessions_v1.factions_council"),
        "factions_guild": lambda: import_module("skeleton.forge.dialogue_sessions_v1.factions_guild"),
        "factions_reputation": lambda: import_module("skeleton.forge.dialogue_sessions_v1.factions_reputation"),
        "factions_truce": lambda: import_module("skeleton.forge.dialogue_sessions_v1.factions_truce"),
        "mystery_discovery": lambda: import_module("skeleton.forge.dialogue_sessions_v1.mystery_discovery"),
        "mystery_evidence": lambda: import_module("skeleton.forge.dialogue_sessions_v1.mystery_evidence"),
        "mystery_interview": lambda: import_module("skeleton.forge.dialogue_sessions_v1.mystery_interview"),
        "mystery_resolution": lambda: import_module("skeleton.forge.dialogue_sessions_v1.mystery_resolution"),
        "mystery_testimony": lambda: import_module("skeleton.forge.dialogue_sessions_v1.mystery_testimony"),
    }),
    "faction_governance_v1": MappingProxyType({
        "arcane_academy_access": lambda: import_module("skeleton.forge.faction_governance_v1.arcane_academy_access"),
        "arcane_mana_reserve": lambda: import_module("skeleton.forge.faction_governance_v1.arcane_mana_reserve"),
        "arcane_relic_custody": lambda: import_module("skeleton.forge.faction_governance_v1.arcane_relic_custody"),
        "arcane_ritual_license": lambda: import_module("skeleton.forge.faction_governance_v1.arcane_ritual_license"),
        "arcane_ward_maintenance": lambda: import_module("skeleton.forge.faction_governance_v1.arcane_ward_maintenance"),
        "civic_emergency_budget": lambda: import_module("skeleton.forge.faction_governance_v1.civic_emergency_budget"),
        "civic_public_works": lambda: import_module("skeleton.forge.faction_governance_v1.civic_public_works"),
        "civic_town_charter": lambda: import_module("skeleton.forge.faction_governance_v1.civic_town_charter"),
        "civic_water_allocation": lambda: import_module("skeleton.forge.faction_governance_v1.civic_water_allocation"),
        "civic_zoning": lambda: import_module("skeleton.forge.faction_governance_v1.civic_zoning"),
        "cosmos_habitat_expansion": lambda: import_module("skeleton.forge.faction_governance_v1.cosmos_habitat_expansion"),
        "cosmos_orbital_traffic": lambda: import_module("skeleton.forge.faction_governance_v1.cosmos_orbital_traffic"),
        "cosmos_oxygen_reserve": lambda: import_module("skeleton.forge.faction_governance_v1.cosmos_oxygen_reserve"),
        "cosmos_station_council": lambda: import_module("skeleton.forge.faction_governance_v1.cosmos_station_council"),
        "cosmos_survey_claim": lambda: import_module("skeleton.forge.faction_governance_v1.cosmos_survey_claim"),
        "ecology_forest_guardianship": lambda: import_module("skeleton.forge.faction_governance_v1.ecology_forest_guardianship"),
        "ecology_habitat_protection": lambda: import_module("skeleton.forge.faction_governance_v1.ecology_habitat_protection"),
        "ecology_harvest_limits": lambda: import_module("skeleton.forge.faction_governance_v1.ecology_harvest_limits"),
        "ecology_river_restoration": lambda: import_module("skeleton.forge.faction_governance_v1.ecology_river_restoration"),
        "ecology_wildlife_corridor": lambda: import_module("skeleton.forge.faction_governance_v1.ecology_wildlife_corridor"),
        "frontier_caravan_access": lambda: import_module("skeleton.forge.faction_governance_v1.frontier_caravan_access"),
        "frontier_defense_rotation": lambda: import_module("skeleton.forge.faction_governance_v1.frontier_defense_rotation"),
        "frontier_land_stewardship": lambda: import_module("skeleton.forge.faction_governance_v1.frontier_land_stewardship"),
        "frontier_outpost": lambda: import_module("skeleton.forge.faction_governance_v1.frontier_outpost"),
        "frontier_survey_permits": lambda: import_module("skeleton.forge.faction_governance_v1.frontier_survey_permits"),
        "guild_craft_standards": lambda: import_module("skeleton.forge.faction_governance_v1.guild_craft_standards"),
        "guild_leadership": lambda: import_module("skeleton.forge.faction_governance_v1.guild_leadership"),
        "guild_membership": lambda: import_module("skeleton.forge.faction_governance_v1.guild_membership"),
        "guild_resource_pool": lambda: import_module("skeleton.forge.faction_governance_v1.guild_resource_pool"),
        "guild_training": lambda: import_module("skeleton.forge.faction_governance_v1.guild_training"),
        "maritime_fishing_quotas": lambda: import_module("skeleton.forge.faction_governance_v1.maritime_fishing_quotas"),
        "maritime_fleet_maintenance": lambda: import_module("skeleton.forge.faction_governance_v1.maritime_fleet_maintenance"),
        "maritime_navigation_rules": lambda: import_module("skeleton.forge.faction_governance_v1.maritime_navigation_rules"),
        "maritime_port_access": lambda: import_module("skeleton.forge.faction_governance_v1.maritime_port_access"),
        "maritime_rescue_funding": lambda: import_module("skeleton.forge.faction_governance_v1.maritime_rescue_funding"),
        "scholarship_archive_access": lambda: import_module("skeleton.forge.faction_governance_v1.scholarship_archive_access"),
        "scholarship_ethics_review": lambda: import_module("skeleton.forge.faction_governance_v1.scholarship_ethics_review"),
        "scholarship_expedition_grant": lambda: import_module("skeleton.forge.faction_governance_v1.scholarship_expedition_grant"),
        "scholarship_library_charter": lambda: import_module("skeleton.forge.faction_governance_v1.scholarship_library_charter"),
        "scholarship_research_funding": lambda: import_module("skeleton.forge.faction_governance_v1.scholarship_research_funding"),
        "security_border_access": lambda: import_module("skeleton.forge.faction_governance_v1.security_border_access"),
        "security_incident_review": lambda: import_module("skeleton.forge.faction_governance_v1.security_incident_review"),
        "security_patrol_budget": lambda: import_module("skeleton.forge.faction_governance_v1.security_patrol_budget"),
        "security_shelter_priority": lambda: import_module("skeleton.forge.faction_governance_v1.security_shelter_priority"),
        "security_watch_rotation": lambda: import_module("skeleton.forge.faction_governance_v1.security_watch_rotation"),
        "trade_market_stalls": lambda: import_module("skeleton.forge.faction_governance_v1.trade_market_stalls"),
        "trade_merchant_seats": lambda: import_module("skeleton.forge.faction_governance_v1.trade_merchant_seats"),
        "trade_route_charter": lambda: import_module("skeleton.forge.faction_governance_v1.trade_route_charter"),
        "trade_supply_priority": lambda: import_module("skeleton.forge.faction_governance_v1.trade_supply_priority"),
        "trade_tariff_rule": lambda: import_module("skeleton.forge.faction_governance_v1.trade_tariff_rule"),
    }),
    "game_mechanics_v2": MappingProxyType({
        "alertness": lambda: import_module("skeleton.forge.game_mechanics_v2.alertness"),
        "ammo": lambda: import_module("skeleton.forge.game_mechanics_v2.ammo"),
        "attunement": lambda: import_module("skeleton.forge.game_mechanics_v2.attunement"),
        "battery": lambda: import_module("skeleton.forge.game_mechanics_v2.battery"),
        "charge": lambda: import_module("skeleton.forge.game_mechanics_v2.charge"),
        "contamination": lambda: import_module("skeleton.forge.game_mechanics_v2.contamination"),
        "corruption": lambda: import_module("skeleton.forge.game_mechanics_v2.corruption"),
        "courage": lambda: import_module("skeleton.forge.game_mechanics_v2.courage"),
        "currency": lambda: import_module("skeleton.forge.game_mechanics_v2.currency"),
        "deception": lambda: import_module("skeleton.forge.game_mechanics_v2.deception"),
        "durability": lambda: import_module("skeleton.forge.game_mechanics_v2.durability"),
        "ecosystem_health": lambda: import_module("skeleton.forge.game_mechanics_v2.ecosystem_health"),
        "empathy": lambda: import_module("skeleton.forge.game_mechanics_v2.empathy"),
        "encumbrance": lambda: import_module("skeleton.forge.game_mechanics_v2.encumbrance"),
        "fatigue": lambda: import_module("skeleton.forge.game_mechanics_v2.fatigue"),
        "fear": lambda: import_module("skeleton.forge.game_mechanics_v2.fear"),
        "focus": lambda: import_module("skeleton.forge.game_mechanics_v2.focus"),
        "fuel": lambda: import_module("skeleton.forge.game_mechanics_v2.fuel"),
        "hazard": lambda: import_module("skeleton.forge.game_mechanics_v2.hazard"),
        "heat": lambda: import_module("skeleton.forge.game_mechanics_v2.heat"),
        "hunger": lambda: import_module("skeleton.forge.game_mechanics_v2.hunger"),
        "hydration": lambda: import_module("skeleton.forge.game_mechanics_v2.hydration"),
        "influence": lambda: import_module("skeleton.forge.game_mechanics_v2.influence"),
        "integrity": lambda: import_module("skeleton.forge.game_mechanics_v2.integrity"),
        "loyalty": lambda: import_module("skeleton.forge.game_mechanics_v2.loyalty"),
        "mana": lambda: import_module("skeleton.forge.game_mechanics_v2.mana"),
        "momentum": lambda: import_module("skeleton.forge.game_mechanics_v2.momentum"),
        "morale": lambda: import_module("skeleton.forge.game_mechanics_v2.morale"),
        "noise": lambda: import_module("skeleton.forge.game_mechanics_v2.noise"),
        "overdrive": lambda: import_module("skeleton.forge.game_mechanics_v2.overdrive"),
        "oxygen": lambda: import_module("skeleton.forge.game_mechanics_v2.oxygen"),
        "rapport": lambda: import_module("skeleton.forge.game_mechanics_v2.rapport"),
        "rations": lambda: import_module("skeleton.forge.game_mechanics_v2.rations"),
        "reputation": lambda: import_module("skeleton.forge.game_mechanics_v2.reputation"),
        "resonance": lambda: import_module("skeleton.forge.game_mechanics_v2.resonance"),
        "rest": lambda: import_module("skeleton.forge.game_mechanics_v2.rest"),
        "salvage": lambda: import_module("skeleton.forge.game_mechanics_v2.salvage"),
        "settlement_welfare": lambda: import_module("skeleton.forge.game_mechanics_v2.settlement_welfare"),
        "shield": lambda: import_module("skeleton.forge.game_mechanics_v2.shield"),
        "stability": lambda: import_module("skeleton.forge.game_mechanics_v2.stability"),
        "stamina": lambda: import_module("skeleton.forge.game_mechanics_v2.stamina"),
        "stress": lambda: import_module("skeleton.forge.game_mechanics_v2.stress"),
        "supply": lambda: import_module("skeleton.forge.game_mechanics_v2.supply"),
        "suspicion": lambda: import_module("skeleton.forge.game_mechanics_v2.suspicion"),
        "temperature": lambda: import_module("skeleton.forge.game_mechanics_v2.temperature"),
        "territory": lambda: import_module("skeleton.forge.game_mechanics_v2.territory"),
        "threat": lambda: import_module("skeleton.forge.game_mechanics_v2.threat"),
        "trust": lambda: import_module("skeleton.forge.game_mechanics_v2.trust"),
        "visibility": lambda: import_module("skeleton.forge.game_mechanics_v2.visibility"),
        "weather_exposure": lambda: import_module("skeleton.forge.game_mechanics_v2.weather_exposure"),
    }),
    "market_exchanges_v1": MappingProxyType({
        "agriculture_grain": lambda: import_module("skeleton.forge.market_exchanges_v1.agriculture_grain"),
        "agriculture_livestock_feed": lambda: import_module("skeleton.forge.market_exchanges_v1.agriculture_livestock_feed"),
        "agriculture_orchard_fruit": lambda: import_module("skeleton.forge.market_exchanges_v1.agriculture_orchard_fruit"),
        "agriculture_root_crops": lambda: import_module("skeleton.forge.market_exchanges_v1.agriculture_root_crops"),
        "agriculture_seed_stock": lambda: import_module("skeleton.forge.market_exchanges_v1.agriculture_seed_stock"),
        "arcane_ether_coils": lambda: import_module("skeleton.forge.market_exchanges_v1.arcane_ether_coils"),
        "arcane_mana_crystals": lambda: import_module("skeleton.forge.market_exchanges_v1.arcane_mana_crystals"),
        "arcane_reagent_salts": lambda: import_module("skeleton.forge.market_exchanges_v1.arcane_reagent_salts"),
        "arcane_rune_ink": lambda: import_module("skeleton.forge.market_exchanges_v1.arcane_rune_ink"),
        "arcane_ward_stones": lambda: import_module("skeleton.forge.market_exchanges_v1.arcane_ward_stones"),
        "artisan_furniture": lambda: import_module("skeleton.forge.market_exchanges_v1.artisan_furniture"),
        "artisan_glassware": lambda: import_module("skeleton.forge.market_exchanges_v1.artisan_glassware"),
        "artisan_leatherwork": lambda: import_module("skeleton.forge.market_exchanges_v1.artisan_leatherwork"),
        "artisan_pottery": lambda: import_module("skeleton.forge.market_exchanges_v1.artisan_pottery"),
        "artisan_textiles": lambda: import_module("skeleton.forge.market_exchanges_v1.artisan_textiles"),
        "cosmos_asteroid_minerals": lambda: import_module("skeleton.forge.market_exchanges_v1.cosmos_asteroid_minerals"),
        "cosmos_orbital_spares": lambda: import_module("skeleton.forge.market_exchanges_v1.cosmos_orbital_spares"),
        "cosmos_stellar_samples": lambda: import_module("skeleton.forge.market_exchanges_v1.cosmos_stellar_samples"),
        "cosmos_thermal_blankets": lambda: import_module("skeleton.forge.market_exchanges_v1.cosmos_thermal_blankets"),
        "cosmos_vacuum_seals": lambda: import_module("skeleton.forge.market_exchanges_v1.cosmos_vacuum_seals"),
        "ecology_compost": lambda: import_module("skeleton.forge.market_exchanges_v1.ecology_compost"),
        "ecology_habitat_material": lambda: import_module("skeleton.forge.market_exchanges_v1.ecology_habitat_material"),
        "ecology_pollinator_hives": lambda: import_module("skeleton.forge.market_exchanges_v1.ecology_pollinator_hives"),
        "ecology_river_filters": lambda: import_module("skeleton.forge.market_exchanges_v1.ecology_river_filters"),
        "ecology_saplings": lambda: import_module("skeleton.forge.market_exchanges_v1.ecology_saplings"),
        "frontier_camp_supplies": lambda: import_module("skeleton.forge.market_exchanges_v1.frontier_camp_supplies"),
        "frontier_medicinal_herbs": lambda: import_module("skeleton.forge.market_exchanges_v1.frontier_medicinal_herbs"),
        "frontier_mining_lamps": lambda: import_module("skeleton.forge.market_exchanges_v1.frontier_mining_lamps"),
        "frontier_survey_maps": lambda: import_module("skeleton.forge.market_exchanges_v1.frontier_survey_maps"),
        "frontier_trail_rations": lambda: import_module("skeleton.forge.market_exchanges_v1.frontier_trail_rations"),
        "maritime_fresh_fish": lambda: import_module("skeleton.forge.market_exchanges_v1.maritime_fresh_fish"),
        "maritime_navigation_charts": lambda: import_module("skeleton.forge.market_exchanges_v1.maritime_navigation_charts"),
        "maritime_sailcloth": lambda: import_module("skeleton.forge.market_exchanges_v1.maritime_sailcloth"),
        "maritime_salted_cargo": lambda: import_module("skeleton.forge.market_exchanges_v1.maritime_salted_cargo"),
        "maritime_ship_timber": lambda: import_module("skeleton.forge.market_exchanges_v1.maritime_ship_timber"),
        "metals_alloy_stock": lambda: import_module("skeleton.forge.market_exchanges_v1.metals_alloy_stock"),
        "metals_copper_ingots": lambda: import_module("skeleton.forge.market_exchanges_v1.metals_copper_ingots"),
        "metals_forged_tools": lambda: import_module("skeleton.forge.market_exchanges_v1.metals_forged_tools"),
        "metals_iron_ore": lambda: import_module("skeleton.forge.market_exchanges_v1.metals_iron_ore"),
        "metals_silver_filings": lambda: import_module("skeleton.forge.market_exchanges_v1.metals_silver_filings"),
        "settlement_building_stone": lambda: import_module("skeleton.forge.market_exchanges_v1.settlement_building_stone"),
        "settlement_clean_water": lambda: import_module("skeleton.forge.market_exchanges_v1.settlement_clean_water"),
        "settlement_heating_fuel": lambda: import_module("skeleton.forge.market_exchanges_v1.settlement_heating_fuel"),
        "settlement_medical_kits": lambda: import_module("skeleton.forge.market_exchanges_v1.settlement_medical_kits"),
        "settlement_repair_parts": lambda: import_module("skeleton.forge.market_exchanges_v1.settlement_repair_parts"),
        "technology_circuit_parts": lambda: import_module("skeleton.forge.market_exchanges_v1.technology_circuit_parts"),
        "technology_data_slates": lambda: import_module("skeleton.forge.market_exchanges_v1.technology_data_slates"),
        "technology_optic_lenses": lambda: import_module("skeleton.forge.market_exchanges_v1.technology_optic_lenses"),
        "technology_power_cells": lambda: import_module("skeleton.forge.market_exchanges_v1.technology_power_cells"),
        "technology_sensor_arrays": lambda: import_module("skeleton.forge.market_exchanges_v1.technology_sensor_arrays"),
    }),
    "npc_behaviors_v1": MappingProxyType({
        "academy_apprentice": lambda: import_module("skeleton.forge.npc_behaviors_v1.academy_apprentice"),
        "academy_examiner": lambda: import_module("skeleton.forge.npc_behaviors_v1.academy_examiner"),
        "academy_librarian": lambda: import_module("skeleton.forge.npc_behaviors_v1.academy_librarian"),
        "academy_mentor": lambda: import_module("skeleton.forge.npc_behaviors_v1.academy_mentor"),
        "academy_researcher": lambda: import_module("skeleton.forge.npc_behaviors_v1.academy_researcher"),
        "arcane_oracle": lambda: import_module("skeleton.forge.npc_behaviors_v1.arcane_oracle"),
        "arcane_ritualist": lambda: import_module("skeleton.forge.npc_behaviors_v1.arcane_ritualist"),
        "arcane_rune_smith": lambda: import_module("skeleton.forge.npc_behaviors_v1.arcane_rune_smith"),
        "arcane_spell_scholar": lambda: import_module("skeleton.forge.npc_behaviors_v1.arcane_spell_scholar"),
        "arcane_ward_keeper": lambda: import_module("skeleton.forge.npc_behaviors_v1.arcane_ward_keeper"),
        "court_ambassador": lambda: import_module("skeleton.forge.npc_behaviors_v1.court_ambassador"),
        "court_archivist": lambda: import_module("skeleton.forge.npc_behaviors_v1.court_archivist"),
        "court_chancellor": lambda: import_module("skeleton.forge.npc_behaviors_v1.court_chancellor"),
        "court_diplomat": lambda: import_module("skeleton.forge.npc_behaviors_v1.court_diplomat"),
        "court_magistrate": lambda: import_module("skeleton.forge.npc_behaviors_v1.court_magistrate"),
        "crisis_dispatcher": lambda: import_module("skeleton.forge.npc_behaviors_v1.crisis_dispatcher"),
        "crisis_evacuation_guide": lambda: import_module("skeleton.forge.npc_behaviors_v1.crisis_evacuation_guide"),
        "crisis_medic": lambda: import_module("skeleton.forge.npc_behaviors_v1.crisis_medic"),
        "crisis_rescuer": lambda: import_module("skeleton.forge.npc_behaviors_v1.crisis_rescuer"),
        "crisis_shelter_lead": lambda: import_module("skeleton.forge.npc_behaviors_v1.crisis_shelter_lead"),
        "ecology_beast_keeper": lambda: import_module("skeleton.forge.npc_behaviors_v1.ecology_beast_keeper"),
        "ecology_conservationist": lambda: import_module("skeleton.forge.npc_behaviors_v1.ecology_conservationist"),
        "ecology_habitat_restorer": lambda: import_module("skeleton.forge.npc_behaviors_v1.ecology_habitat_restorer"),
        "ecology_river_warden": lambda: import_module("skeleton.forge.npc_behaviors_v1.ecology_river_warden"),
        "ecology_seed_custodian": lambda: import_module("skeleton.forge.npc_behaviors_v1.ecology_seed_custodian"),
        "frontier_caravan_guard": lambda: import_module("skeleton.forge.npc_behaviors_v1.frontier_caravan_guard"),
        "frontier_homesteader": lambda: import_module("skeleton.forge.npc_behaviors_v1.frontier_homesteader"),
        "frontier_prospector": lambda: import_module("skeleton.forge.npc_behaviors_v1.frontier_prospector"),
        "frontier_surveyor": lambda: import_module("skeleton.forge.npc_behaviors_v1.frontier_surveyor"),
        "frontier_trail_guide": lambda: import_module("skeleton.forge.npc_behaviors_v1.frontier_trail_guide"),
        "maritime_fisher": lambda: import_module("skeleton.forge.npc_behaviors_v1.maritime_fisher"),
        "maritime_harbormaster": lambda: import_module("skeleton.forge.npc_behaviors_v1.maritime_harbormaster"),
        "maritime_navigator": lambda: import_module("skeleton.forge.npc_behaviors_v1.maritime_navigator"),
        "maritime_salvager": lambda: import_module("skeleton.forge.npc_behaviors_v1.maritime_salvager"),
        "maritime_shipwright": lambda: import_module("skeleton.forge.npc_behaviors_v1.maritime_shipwright"),
        "settlement_baker": lambda: import_module("skeleton.forge.npc_behaviors_v1.settlement_baker"),
        "settlement_healer": lambda: import_module("skeleton.forge.npc_behaviors_v1.settlement_healer"),
        "settlement_market_broker": lambda: import_module("skeleton.forge.npc_behaviors_v1.settlement_market_broker"),
        "settlement_watch_captain": lambda: import_module("skeleton.forge.npc_behaviors_v1.settlement_watch_captain"),
        "settlement_water_keeper": lambda: import_module("skeleton.forge.npc_behaviors_v1.settlement_water_keeper"),
        "underworld_fixer": lambda: import_module("skeleton.forge.npc_behaviors_v1.underworld_fixer"),
        "underworld_informant": lambda: import_module("skeleton.forge.npc_behaviors_v1.underworld_informant"),
        "underworld_lookout": lambda: import_module("skeleton.forge.npc_behaviors_v1.underworld_lookout"),
        "underworld_mediator": lambda: import_module("skeleton.forge.npc_behaviors_v1.underworld_mediator"),
        "underworld_smuggler": lambda: import_module("skeleton.forge.npc_behaviors_v1.underworld_smuggler"),
        "wilderness_forager": lambda: import_module("skeleton.forge.npc_behaviors_v1.wilderness_forager"),
        "wilderness_herbalist": lambda: import_module("skeleton.forge.npc_behaviors_v1.wilderness_herbalist"),
        "wilderness_ranger": lambda: import_module("skeleton.forge.npc_behaviors_v1.wilderness_ranger"),
        "wilderness_scout": lambda: import_module("skeleton.forge.npc_behaviors_v1.wilderness_scout"),
        "wilderness_tracker": lambda: import_module("skeleton.forge.npc_behaviors_v1.wilderness_tracker"),
    }),
    "production_pipelines_v1": MappingProxyType({
        "agriculture_drying_rack": lambda: import_module("skeleton.forge.production_pipelines_v1.agriculture_drying_rack"),
        "agriculture_harvest_crate": lambda: import_module("skeleton.forge.production_pipelines_v1.agriculture_harvest_crate"),
        "agriculture_irrigation_valve": lambda: import_module("skeleton.forge.production_pipelines_v1.agriculture_irrigation_valve"),
        "agriculture_seed_mix": lambda: import_module("skeleton.forge.production_pipelines_v1.agriculture_seed_mix"),
        "agriculture_soil_amendment": lambda: import_module("skeleton.forge.production_pipelines_v1.agriculture_soil_amendment"),
        "alchemy_binding_resin": lambda: import_module("skeleton.forge.production_pipelines_v1.alchemy_binding_resin"),
        "alchemy_clarity_draught": lambda: import_module("skeleton.forge.production_pipelines_v1.alchemy_clarity_draught"),
        "alchemy_healing_tonic": lambda: import_module("skeleton.forge.production_pipelines_v1.alchemy_healing_tonic"),
        "alchemy_luminous_salts": lambda: import_module("skeleton.forge.production_pipelines_v1.alchemy_luminous_salts"),
        "alchemy_ward_ink": lambda: import_module("skeleton.forge.production_pipelines_v1.alchemy_ward_ink"),
        "arcane_mana_vessel": lambda: import_module("skeleton.forge.production_pipelines_v1.arcane_mana_vessel"),
        "arcane_portal_key": lambda: import_module("skeleton.forge.production_pipelines_v1.arcane_portal_key"),
        "arcane_ritual_lens": lambda: import_module("skeleton.forge.production_pipelines_v1.arcane_ritual_lens"),
        "arcane_rune_focus": lambda: import_module("skeleton.forge.production_pipelines_v1.arcane_rune_focus"),
        "arcane_ward_plate": lambda: import_module("skeleton.forge.production_pipelines_v1.arcane_ward_plate"),
        "carpentry_bridge_support": lambda: import_module("skeleton.forge.production_pipelines_v1.carpentry_bridge_support"),
        "carpentry_furniture_panel": lambda: import_module("skeleton.forge.production_pipelines_v1.carpentry_furniture_panel"),
        "carpentry_shelter_frame": lambda: import_module("skeleton.forge.production_pipelines_v1.carpentry_shelter_frame"),
        "carpentry_storage_chest": lambda: import_module("skeleton.forge.production_pipelines_v1.carpentry_storage_chest"),
        "carpentry_wooden_cart": lambda: import_module("skeleton.forge.production_pipelines_v1.carpentry_wooden_cart"),
        "cosmos_airlock_seal": lambda: import_module("skeleton.forge.production_pipelines_v1.cosmos_airlock_seal"),
        "cosmos_radiation_shield": lambda: import_module("skeleton.forge.production_pipelines_v1.cosmos_radiation_shield"),
        "cosmos_survey_probe": lambda: import_module("skeleton.forge.production_pipelines_v1.cosmos_survey_probe"),
        "cosmos_thermal_panel": lambda: import_module("skeleton.forge.production_pipelines_v1.cosmos_thermal_panel"),
        "cosmos_thruster_nozzle": lambda: import_module("skeleton.forge.production_pipelines_v1.cosmos_thruster_nozzle"),
        "ecology_habitat_box": lambda: import_module("skeleton.forge.production_pipelines_v1.ecology_habitat_box"),
        "ecology_pollinator_shelter": lambda: import_module("skeleton.forge.production_pipelines_v1.ecology_pollinator_shelter"),
        "ecology_sapling_guard": lambda: import_module("skeleton.forge.production_pipelines_v1.ecology_sapling_guard"),
        "ecology_soil_sampler": lambda: import_module("skeleton.forge.production_pipelines_v1.ecology_soil_sampler"),
        "ecology_water_filter": lambda: import_module("skeleton.forge.production_pipelines_v1.ecology_water_filter"),
        "engineering_control_board": lambda: import_module("skeleton.forge.production_pipelines_v1.engineering_control_board"),
        "engineering_cooling_array": lambda: import_module("skeleton.forge.production_pipelines_v1.engineering_cooling_array"),
        "engineering_power_module": lambda: import_module("skeleton.forge.production_pipelines_v1.engineering_power_module"),
        "engineering_repair_kit": lambda: import_module("skeleton.forge.production_pipelines_v1.engineering_repair_kit"),
        "engineering_sensor_housing": lambda: import_module("skeleton.forge.production_pipelines_v1.engineering_sensor_housing"),
        "maritime_anchor_chain": lambda: import_module("skeleton.forge.production_pipelines_v1.maritime_anchor_chain"),
        "maritime_buoy_float": lambda: import_module("skeleton.forge.production_pipelines_v1.maritime_buoy_float"),
        "maritime_hull_patch": lambda: import_module("skeleton.forge.production_pipelines_v1.maritime_hull_patch"),
        "maritime_navigation_beacon": lambda: import_module("skeleton.forge.production_pipelines_v1.maritime_navigation_beacon"),
        "maritime_rope_coil": lambda: import_module("skeleton.forge.production_pipelines_v1.maritime_rope_coil"),
        "smithing_bronze_fittings": lambda: import_module("skeleton.forge.production_pipelines_v1.smithing_bronze_fittings"),
        "smithing_copper_wire": lambda: import_module("skeleton.forge.production_pipelines_v1.smithing_copper_wire"),
        "smithing_iron_tools": lambda: import_module("skeleton.forge.production_pipelines_v1.smithing_iron_tools"),
        "smithing_reinforced_plates": lambda: import_module("skeleton.forge.production_pipelines_v1.smithing_reinforced_plates"),
        "smithing_steel_blades": lambda: import_module("skeleton.forge.production_pipelines_v1.smithing_steel_blades"),
        "textiles_insulated_lining": lambda: import_module("skeleton.forge.production_pipelines_v1.textiles_insulated_lining"),
        "textiles_medical_bandage": lambda: import_module("skeleton.forge.production_pipelines_v1.textiles_medical_bandage"),
        "textiles_sailcloth_panel": lambda: import_module("skeleton.forge.production_pipelines_v1.textiles_sailcloth_panel"),
        "textiles_travel_cloak": lambda: import_module("skeleton.forge.production_pipelines_v1.textiles_travel_cloak"),
        "textiles_woven_tent": lambda: import_module("skeleton.forge.production_pipelines_v1.textiles_woven_tent"),
    }),
    "questflows_v1": MappingProxyType({
        "combat_boss_phase": lambda: import_module("skeleton.forge.questflows_v1.combat_boss_phase"),
        "combat_defense": lambda: import_module("skeleton.forge.questflows_v1.combat_defense"),
        "combat_encounter": lambda: import_module("skeleton.forge.questflows_v1.combat_encounter"),
        "combat_skirmish": lambda: import_module("skeleton.forge.questflows_v1.combat_skirmish"),
        "combat_tactical_objective": lambda: import_module("skeleton.forge.questflows_v1.combat_tactical_objective"),
        "companions_bond": lambda: import_module("skeleton.forge.questflows_v1.companions_bond"),
        "companions_loyalty_trial": lambda: import_module("skeleton.forge.questflows_v1.companions_loyalty_trial"),
        "companions_rescue": lambda: import_module("skeleton.forge.questflows_v1.companions_rescue"),
        "companions_reunion": lambda: import_module("skeleton.forge.questflows_v1.companions_reunion"),
        "companions_training": lambda: import_module("skeleton.forge.questflows_v1.companions_training"),
        "crafting_assembly": lambda: import_module("skeleton.forge.questflows_v1.crafting_assembly"),
        "crafting_blueprint": lambda: import_module("skeleton.forge.questflows_v1.crafting_blueprint"),
        "crafting_enchantment": lambda: import_module("skeleton.forge.questflows_v1.crafting_enchantment"),
        "crafting_prototype": lambda: import_module("skeleton.forge.questflows_v1.crafting_prototype"),
        "crafting_refinement": lambda: import_module("skeleton.forge.questflows_v1.crafting_refinement"),
        "endgame_ascension": lambda: import_module("skeleton.forge.questflows_v1.endgame_ascension"),
        "endgame_legacy": lambda: import_module("skeleton.forge.questflows_v1.endgame_legacy"),
        "endgame_new_game_plus": lambda: import_module("skeleton.forge.questflows_v1.endgame_new_game_plus"),
        "endgame_reconstruction": lambda: import_module("skeleton.forge.questflows_v1.endgame_reconstruction"),
        "endgame_world_convergence": lambda: import_module("skeleton.forge.questflows_v1.endgame_world_convergence"),
        "exploration_cartography": lambda: import_module("skeleton.forge.questflows_v1.exploration_cartography"),
        "exploration_expedition": lambda: import_module("skeleton.forge.questflows_v1.exploration_expedition"),
        "exploration_landmark_discovery": lambda: import_module("skeleton.forge.questflows_v1.exploration_landmark_discovery"),
        "exploration_survey": lambda: import_module("skeleton.forge.questflows_v1.exploration_survey"),
        "exploration_wayfinding": lambda: import_module("skeleton.forge.questflows_v1.exploration_wayfinding"),
        "factions_allegiance": lambda: import_module("skeleton.forge.questflows_v1.factions_allegiance"),
        "factions_defection": lambda: import_module("skeleton.forge.questflows_v1.factions_defection"),
        "factions_diplomacy": lambda: import_module("skeleton.forge.questflows_v1.factions_diplomacy"),
        "factions_negotiation": lambda: import_module("skeleton.forge.questflows_v1.factions_negotiation"),
        "factions_treaty": lambda: import_module("skeleton.forge.questflows_v1.factions_treaty"),
        "investigation_case_resolution": lambda: import_module("skeleton.forge.questflows_v1.investigation_case_resolution"),
        "investigation_clue_chain": lambda: import_module("skeleton.forge.questflows_v1.investigation_clue_chain"),
        "investigation_deduction": lambda: import_module("skeleton.forge.questflows_v1.investigation_deduction"),
        "investigation_forensics": lambda: import_module("skeleton.forge.questflows_v1.investigation_forensics"),
        "investigation_interrogation": lambda: import_module("skeleton.forge.questflows_v1.investigation_interrogation"),
        "mobility_convoy": lambda: import_module("skeleton.forge.questflows_v1.mobility_convoy"),
        "mobility_evacuation": lambda: import_module("skeleton.forge.questflows_v1.mobility_evacuation"),
        "mobility_navigation": lambda: import_module("skeleton.forge.questflows_v1.mobility_navigation"),
        "mobility_portal_activation": lambda: import_module("skeleton.forge.questflows_v1.mobility_portal_activation"),
        "mobility_vehicle_repair": lambda: import_module("skeleton.forge.questflows_v1.mobility_vehicle_repair"),
        "narrative_dialogue_arc": lambda: import_module("skeleton.forge.questflows_v1.narrative_dialogue_arc"),
        "narrative_epilogue": lambda: import_module("skeleton.forge.questflows_v1.narrative_epilogue"),
        "narrative_flashback": lambda: import_module("skeleton.forge.questflows_v1.narrative_flashback"),
        "narrative_mystery_thread": lambda: import_module("skeleton.forge.questflows_v1.narrative_mystery_thread"),
        "narrative_revelation": lambda: import_module("skeleton.forge.questflows_v1.narrative_revelation"),
        "world_ecosystem": lambda: import_module("skeleton.forge.questflows_v1.world_ecosystem"),
        "world_restoration": lambda: import_module("skeleton.forge.questflows_v1.world_restoration"),
        "world_settlement": lambda: import_module("skeleton.forge.questflows_v1.world_settlement"),
        "world_trade_route": lambda: import_module("skeleton.forge.questflows_v1.world_trade_route"),
        "world_weather_response": lambda: import_module("skeleton.forge.questflows_v1.world_weather_response"),
    }),
    "route_planners_v1": MappingProxyType({
        "air_airship": lambda: import_module("skeleton.forge.route_planners_v1.air_airship"),
        "air_drone_corridor": lambda: import_module("skeleton.forge.route_planners_v1.air_drone_corridor"),
        "air_glider": lambda: import_module("skeleton.forge.route_planners_v1.air_glider"),
        "air_helicopter": lambda: import_module("skeleton.forge.route_planners_v1.air_helicopter"),
        "air_high_altitude": lambda: import_module("skeleton.forge.route_planners_v1.air_high_altitude"),
        "arcane_blink_jump": lambda: import_module("skeleton.forge.route_planners_v1.arcane_blink_jump"),
        "arcane_dream_path": lambda: import_module("skeleton.forge.route_planners_v1.arcane_dream_path"),
        "arcane_leyline": lambda: import_module("skeleton.forge.route_planners_v1.arcane_leyline"),
        "arcane_phase_bridge": lambda: import_module("skeleton.forge.route_planners_v1.arcane_phase_bridge"),
        "arcane_portal_network": lambda: import_module("skeleton.forge.route_planners_v1.arcane_portal_network"),
        "endgame_multiworld_link": lambda: import_module("skeleton.forge.route_planners_v1.endgame_multiworld_link"),
        "endgame_postgame_exploration": lambda: import_module("skeleton.forge.route_planners_v1.endgame_postgame_exploration"),
        "endgame_reconstruction_route": lambda: import_module("skeleton.forge.route_planners_v1.endgame_reconstruction_route"),
        "endgame_secret_return": lambda: import_module("skeleton.forge.route_planners_v1.endgame_secret_return"),
        "endgame_world_gate": lambda: import_module("skeleton.forge.route_planners_v1.endgame_world_gate"),
        "ground_desert_crossing": lambda: import_module("skeleton.forge.route_planners_v1.ground_desert_crossing"),
        "ground_footpath": lambda: import_module("skeleton.forge.route_planners_v1.ground_footpath"),
        "ground_forest_trail": lambda: import_module("skeleton.forge.route_planners_v1.ground_forest_trail"),
        "ground_mountain_pass": lambda: import_module("skeleton.forge.route_planners_v1.ground_mountain_pass"),
        "ground_swamp_boardwalk": lambda: import_module("skeleton.forge.route_planners_v1.ground_swamp_boardwalk"),
        "logistics_caravan": lambda: import_module("skeleton.forge.route_planners_v1.logistics_caravan"),
        "logistics_cargo_rail": lambda: import_module("skeleton.forge.route_planners_v1.logistics_cargo_rail"),
        "logistics_civilian_evacuation": lambda: import_module("skeleton.forge.route_planners_v1.logistics_civilian_evacuation"),
        "logistics_medical_transport": lambda: import_module("skeleton.forge.route_planners_v1.logistics_medical_transport"),
        "logistics_supply_convoy": lambda: import_module("skeleton.forge.route_planners_v1.logistics_supply_convoy"),
        "space_asteroid_field": lambda: import_module("skeleton.forge.route_planners_v1.space_asteroid_field"),
        "space_lunar_rover": lambda: import_module("skeleton.forge.route_planners_v1.space_lunar_rover"),
        "space_nebula_transit": lambda: import_module("skeleton.forge.route_planners_v1.space_nebula_transit"),
        "space_orbital_transfer": lambda: import_module("skeleton.forge.route_planners_v1.space_orbital_transfer"),
        "space_station_docking": lambda: import_module("skeleton.forge.route_planners_v1.space_station_docking"),
        "stealth_concealed_passage": lambda: import_module("skeleton.forge.route_planners_v1.stealth_concealed_passage"),
        "stealth_disguise_route": lambda: import_module("skeleton.forge.route_planners_v1.stealth_disguise_route"),
        "stealth_low_noise": lambda: import_module("skeleton.forge.route_planners_v1.stealth_low_noise"),
        "stealth_patrol_evasion": lambda: import_module("skeleton.forge.route_planners_v1.stealth_patrol_evasion"),
        "stealth_shadow_corridor": lambda: import_module("skeleton.forge.route_planners_v1.stealth_shadow_corridor"),
        "urban_alleyway": lambda: import_module("skeleton.forge.route_planners_v1.urban_alleyway"),
        "urban_rooftop_route": lambda: import_module("skeleton.forge.route_planners_v1.urban_rooftop_route"),
        "urban_service_tunnel": lambda: import_module("skeleton.forge.route_planners_v1.urban_service_tunnel"),
        "urban_street_grid": lambda: import_module("skeleton.forge.route_planners_v1.urban_street_grid"),
        "urban_subway_transfer": lambda: import_module("skeleton.forge.route_planners_v1.urban_subway_transfer"),
        "water_canal_network": lambda: import_module("skeleton.forge.route_planners_v1.water_canal_network"),
        "water_coastal_sailing": lambda: import_module("skeleton.forge.route_planners_v1.water_coastal_sailing"),
        "water_deep_sea": lambda: import_module("skeleton.forge.route_planners_v1.water_deep_sea"),
        "water_island_hopping": lambda: import_module("skeleton.forge.route_planners_v1.water_island_hopping"),
        "water_river_passage": lambda: import_module("skeleton.forge.route_planners_v1.water_river_passage"),
        "weather_flood_evacuation": lambda: import_module("skeleton.forge.route_planners_v1.weather_flood_evacuation"),
        "weather_fog_navigation": lambda: import_module("skeleton.forge.route_planners_v1.weather_fog_navigation"),
        "weather_heat_avoidance": lambda: import_module("skeleton.forge.route_planners_v1.weather_heat_avoidance"),
        "weather_snow_route": lambda: import_module("skeleton.forge.route_planners_v1.weather_snow_route"),
        "weather_storm_detour": lambda: import_module("skeleton.forge.route_planners_v1.weather_storm_detour"),
    }),
    "world_events_v1": MappingProxyType({
        "arcane_astral_alignment": lambda: import_module("skeleton.forge.world_events_v1.arcane_astral_alignment"),
        "arcane_mana_tide": lambda: import_module("skeleton.forge.world_events_v1.arcane_mana_tide"),
        "arcane_relic_resonance": lambda: import_module("skeleton.forge.world_events_v1.arcane_relic_resonance"),
        "arcane_rift_instability": lambda: import_module("skeleton.forge.world_events_v1.arcane_rift_instability"),
        "arcane_ward_flicker": lambda: import_module("skeleton.forge.world_events_v1.arcane_ward_flicker"),
        "climate_blizzard": lambda: import_module("skeleton.forge.world_events_v1.climate_blizzard"),
        "climate_drought": lambda: import_module("skeleton.forge.world_events_v1.climate_drought"),
        "climate_heatwave": lambda: import_module("skeleton.forge.world_events_v1.climate_heatwave"),
        "climate_monsoon": lambda: import_module("skeleton.forge.world_events_v1.climate_monsoon"),
        "climate_stormfront": lambda: import_module("skeleton.forge.world_events_v1.climate_stormfront"),
        "cosmos_anomaly_pulse": lambda: import_module("skeleton.forge.world_events_v1.cosmos_anomaly_pulse"),
        "cosmos_comet_passage": lambda: import_module("skeleton.forge.world_events_v1.cosmos_comet_passage"),
        "cosmos_meteor_shower": lambda: import_module("skeleton.forge.world_events_v1.cosmos_meteor_shower"),
        "cosmos_orbital_eclipse": lambda: import_module("skeleton.forge.world_events_v1.cosmos_orbital_eclipse"),
        "cosmos_solar_flare": lambda: import_module("skeleton.forge.world_events_v1.cosmos_solar_flare"),
        "diplomacy_alliance_offer": lambda: import_module("skeleton.forge.world_events_v1.diplomacy_alliance_offer"),
        "diplomacy_border_dispute": lambda: import_module("skeleton.forge.world_events_v1.diplomacy_border_dispute"),
        "diplomacy_ceasefire": lambda: import_module("skeleton.forge.world_events_v1.diplomacy_ceasefire"),
        "diplomacy_delegation": lambda: import_module("skeleton.forge.world_events_v1.diplomacy_delegation"),
        "diplomacy_trade_embargo": lambda: import_module("skeleton.forge.world_events_v1.diplomacy_trade_embargo"),
        "ecology_blight": lambda: import_module("skeleton.forge.world_events_v1.ecology_blight"),
        "ecology_bloom": lambda: import_module("skeleton.forge.world_events_v1.ecology_bloom"),
        "ecology_habitat_recovery": lambda: import_module("skeleton.forge.world_events_v1.ecology_habitat_recovery"),
        "ecology_migration": lambda: import_module("skeleton.forge.world_events_v1.ecology_migration"),
        "ecology_predator_shift": lambda: import_module("skeleton.forge.world_events_v1.ecology_predator_shift"),
        "economy_harvest_surplus": lambda: import_module("skeleton.forge.world_events_v1.economy_harvest_surplus"),
        "economy_labor_strike": lambda: import_module("skeleton.forge.world_events_v1.economy_labor_strike"),
        "economy_price_rebalance": lambda: import_module("skeleton.forge.world_events_v1.economy_price_rebalance"),
        "economy_resource_discovery": lambda: import_module("skeleton.forge.world_events_v1.economy_resource_discovery"),
        "economy_supply_shock": lambda: import_module("skeleton.forge.world_events_v1.economy_supply_shock"),
        "exploration_hidden_cache": lambda: import_module("skeleton.forge.world_events_v1.exploration_hidden_cache"),
        "exploration_landslide": lambda: import_module("skeleton.forge.world_events_v1.exploration_landslide"),
        "exploration_lost_signal": lambda: import_module("skeleton.forge.world_events_v1.exploration_lost_signal"),
        "exploration_passage_opening": lambda: import_module("skeleton.forge.world_events_v1.exploration_passage_opening"),
        "exploration_ruin_discovery": lambda: import_module("skeleton.forge.world_events_v1.exploration_ruin_discovery"),
        "security_evacuation_order": lambda: import_module("skeleton.forge.world_events_v1.security_evacuation_order"),
        "security_patrol_change": lambda: import_module("skeleton.forge.world_events_v1.security_patrol_change"),
        "security_raid_warning": lambda: import_module("skeleton.forge.world_events_v1.security_raid_warning"),
        "security_sabotage_alert": lambda: import_module("skeleton.forge.world_events_v1.security_sabotage_alert"),
        "security_siege_pressure": lambda: import_module("skeleton.forge.world_events_v1.security_siege_pressure"),
        "settlement_blackout": lambda: import_module("skeleton.forge.world_events_v1.settlement_blackout"),
        "settlement_civil_repair": lambda: import_module("skeleton.forge.world_events_v1.settlement_civil_repair"),
        "settlement_festival": lambda: import_module("skeleton.forge.world_events_v1.settlement_festival"),
        "settlement_market_surge": lambda: import_module("skeleton.forge.world_events_v1.settlement_market_surge"),
        "settlement_water_shortage": lambda: import_module("skeleton.forge.world_events_v1.settlement_water_shortage"),
        "transport_airship_delay": lambda: import_module("skeleton.forge.world_events_v1.transport_airship_delay"),
        "transport_bridge_failure": lambda: import_module("skeleton.forge.world_events_v1.transport_bridge_failure"),
        "transport_convoy_arrival": lambda: import_module("skeleton.forge.world_events_v1.transport_convoy_arrival"),
        "transport_port_closure": lambda: import_module("skeleton.forge.world_events_v1.transport_port_closure"),
        "transport_road_clearance": lambda: import_module("skeleton.forge.world_events_v1.transport_road_clearance"),
    }),
})
