"""Run explicit cross-file checks without opening a game or invoking project code."""
from __future__ import annotations

import json

from skeleton.game.seams.absolute_final import AbsoluteFinal as MainScene
from skeleton.game.seams.final_history_confirmation import HistoryConfirm as ProgressRecord
from skeleton.game.seams.final_milestone_confirmation import MilestoneConfirm as Goal
from skeleton.game.seams.giga_ultra_mega_hyper_ultimate_supreme import GigaUltraMegaHyperUltimateSupreme as Player
from skeleton.game.seams.hyper_ultimate_supreme import HyperUltimateSupreme as Extraction
from skeleton.game.seams.mega_hyper_ultimate_supreme import MegaHyperUltimateSupreme as RoomCount
from skeleton.game.seams.peta_tera_giga_ultra_mega_hyper_ultimate_supreme import PetaTeraGigaUltraMegaHyperUltimateSupreme as RoomIdentity
from skeleton.game.seams.supreme_final import Supreme as LevelOrder
from skeleton.game.seams.tera_giga_ultra_mega_hyper_ultimate_supreme import TeraGigaUltraMegaHyperUltimateSupreme as Vitality
from skeleton.game.seams.ultimate_supreme import UltimateSupreme as Movement
from skeleton.game.seams.ultra_mega_hyper_ultimate_supreme import UltraMegaHyperUltimateSupreme as MapReachability
from skeleton.forge.seams.absolute_final_sota import AbsoluteFinal as Engine
from skeleton.forge.seams.completion_confirmation import Confirmation as GameScript
from skeleton.forge.seams.final_cutting_edge import FinalSOTA as PlaytestScript
from skeleton.forge.seams.giga_ultra_mega_hyper_ultimate_supreme import GigaUltraMegaHyperUltimateSupreme as StartupBinding
from skeleton.forge.seams.hyper_ultimate_supreme import HyperUltimateSupreme as SceneBinding
from skeleton.forge.seams.mega_hyper_ultimate_supreme import MegaHyperUltimateSupreme as ResourceScope
from skeleton.forge.seams.peta_tera_giga_ultra_mega_hyper_ultimate_supreme import PetaTeraGigaUltraMegaHyperUltimateSupreme as ExportPresets
from skeleton.forge.seams.supreme_final import Supreme as GuideShipped
from skeleton.forge.seams.tera_giga_ultra_mega_hyper_ultimate_supreme import TeraGigaUltraMegaHyperUltimateSupreme as SoundSet
from skeleton.forge.seams.ultimate_completion import Ultimate as SoundReceipts
from skeleton.forge.seams.ultimate_supreme import UltimateSupreme as SoundTheme
from skeleton.forge.seams.ultra_mega_hyper_ultimate_supreme import UltraMegaHyperUltimateSupreme as EraProfiles
from skeleton.cortex.seams.absolute_final_sota import AbsoluteFinal as DesignIdentity
from skeleton.cortex.seams.even_deeper_sota import EvenDeeper as DesignSchema
from skeleton.cortex.seams.giga_ultra_mega_hyper_ultimate_supreme import GigaUltraMegaHyperUltimateSupreme as RuntimeSchema
from skeleton.cortex.seams.hyper_ultimate_supreme import HyperUltimateSupreme as Scope
from skeleton.cortex.seams.mega_hyper_ultimate_supreme import MegaHyperUltimateSupreme as Gameplay
from skeleton.cortex.seams.peta_tera_giga_ultra_mega_hyper_ultimate_supreme import PetaTeraGigaUltraMegaHyperUltimateSupreme as Genre
from skeleton.cortex.seams.supreme_final import Supreme as WorldSeed
from skeleton.cortex.seams.tera_giga_ultra_mega_hyper_ultimate_supreme import TeraGigaUltraMegaHyperUltimateSupreme as WorldEra
from skeleton.cortex.seams.ultimate_supreme import UltimateSupreme as SaveBudget
from skeleton.cortex.seams.ultra_mega_hyper_ultimate_supreme import UltraMegaHyperUltimateSupreme as SaveScope
from skeleton.jeeves.ai.seams.absolute_final import AbsoluteFinal as GameTitle
from skeleton.jeeves.ai.seams.final_cutting_edge import FinalSOTA as CoreLoop
from skeleton.jeeves.ai.seams.giga_ultra_mega_hyper_ultimate_supreme import GigaUltraMegaHyperUltimateSupreme as MovementGuide
from skeleton.jeeves.ai.seams.hyper_ultimate_supreme import HyperUltimateSupreme as EndingGuide
from skeleton.jeeves.ai.seams.mega_hyper_ultimate_supreme import MegaHyperUltimateSupreme as PlayerTip
from skeleton.jeeves.ai.seams.peta_tera_giga_ultra_mega_hyper_ultimate_supreme import PetaTeraGigaUltraMegaHyperUltimateSupreme as Controls
from skeleton.jeeves.ai.seams.supreme_final import Supreme as RecordControls
from skeleton.jeeves.ai.seams.tera_giga_ultra_mega_hyper_ultimate_supreme import TeraGigaUltraMegaHyperUltimateSupreme as ExpeditionGuide
from skeleton.jeeves.ai.seams.ultimate_completion import Ultimate as ExpeditionPolicies
from skeleton.jeeves.ai.seams.ultimate_supreme import UltimateSupreme as Convoy
from skeleton.jeeves.ai.seams.ultra_mega_hyper_ultimate_supreme import UltraMegaHyperUltimateSupreme as Courier

_CHECKS = (
    MainScene,
    ProgressRecord,
    Goal,
    Player,
    Extraction,
    RoomCount,
    RoomIdentity,
    LevelOrder,
    Vitality,
    Movement,
    MapReachability,
    Engine,
    GameScript,
    PlaytestScript,
    StartupBinding,
    SceneBinding,
    ResourceScope,
    ExportPresets,
    GuideShipped,
    SoundSet,
    SoundReceipts,
    SoundTheme,
    EraProfiles,
    DesignIdentity,
    DesignSchema,
    RuntimeSchema,
    Scope,
    Gameplay,
    Genre,
    WorldSeed,
    WorldEra,
    SaveBudget,
    SaveScope,
    GameTitle,
    CoreLoop,
    MovementGuide,
    EndingGuide,
    PlayerTip,
    Controls,
    RecordControls,
    ExpeditionGuide,
    ExpeditionPolicies,
    Convoy,
    Courier,
)


def _replay_expedition(design: dict) -> dict:
    """Recompute the offer from shipped policies. Never trust route IDs in the ZIP."""
    from skeleton.forge.expedition_profiles import expedition

    # Only copy the inputs needed by the planner. In particular, a JSON structure
    # in place of the brief must never be stringified into a selection key.
    if (not isinstance(design.get("spec_id"), str) or len(design["spec_id"]) != 64
            or any(not isinstance(design.get(k, ""), str) or len(design.get(k, "")) > 4000
                   for k in ("brief", "fantasy", "genre"))
            or not isinstance(design.get("gameplay"), dict)
            or design["gameplay"].get("difficulty") not in ("easy", "normal", "hard")):
        return {}
    try:
        return expedition(design, design["gameplay"])
    except (KeyError, OSError, ValueError, TypeError, ImportError):
        return {}


def inspect_contracts(files: dict[str, str]) -> dict:
    evidence = {"files": files}
    for key, name in (("runtime", "interactive_runtime"), ("design", "design_spec"),
                      ("content", "content_bundle"), ("sounds", "forge_sounds"),
                      ("plan", "build_plan"), ("rooms", "rooms")):
        data = json.loads(files[f"data/{name}.json"])
        if not isinstance(data, dict):
            raise ValueError("Expected a project data object")
        evidence[key] = data
    evidence["planned_offer"] = _replay_expedition(evidence["design"])
    checks = [t().confirm(evidence) for t in _CHECKS]
    if ("data/field_challenge.json" in files or "field_challenge" in evidence["runtime"]
            or "Field challenge SHA256 " in str(evidence["design"].get("brief", ""))
            or "res://data/field_challenge.json" in files.get("scripts/runtime/playable_game.gd", "")):
        from skeleton.forge.mechanic_game import verify_mechanic_game
        checks.append({"check": "field_challenge", "passed": verify_mechanic_game(files)})
    failed = [item["check"] for item in checks if item["passed"] is not True]
    return {"checked": len(checks), "failed": failed, "passed": not failed}
