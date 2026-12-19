"""Policy-bound webcrawler plane for AI information gathering."""
from .core import CrawlBudget,CrawlDocument,CrawlEngine,CrawlPolicy,FrontierItem,InMemoryCrawlStore,canonicalize_url,extract_document
from importlib import import_module as _crawler_import_module


# Keep disposable parsers independent of network clients, durable stores and
# research controllers. Each loader has one literal destination. The first name
# is the module itself, followed by the symbols historically exposed here.
_CRAWLER_EXPORTS = {}


def _register_exports(groups, *, public):
    for load, names in groups:
        module, *symbols = names.split()
        _CRAWLER_EXPORTS[module] = (load, None)
        for symbol in symbols:
            _CRAWLER_EXPORTS[symbol] = (load, symbol)
        if public:
            __all__.extend((module, *symbols))


__all__ = [name for name in globals() if not name.startswith("_")]
_register_exports((
    (lambda: _crawler_import_module(".research", __name__), "research EvidenceObservation EvidenceSet ResearchQuery frontier_priority"),
    (lambda: _crawler_import_module(".temporal", __name__), "temporal ChangeEvent TemporalCorpus TemporalVersion"),
    (lambda: _crawler_import_module(".migrations", __name__), "migrations"),
    (lambda: _crawler_import_module(".storage", __name__), "storage SqliteCrawlStore"),
    (lambda: _crawler_import_module(".governance", __name__), "governance HostBudgetController PromotionDecision PromotionGate"),
    (lambda: _crawler_import_module(".ingestion", __name__), "ingestion GovernedIngestor IngestionReceipt"),
    (lambda: _crawler_import_module(".ingestion_registry", __name__), "ingestion_registry DurableIngestionRegistry IngestionLease"),
    (lambda: _crawler_import_module(".outbox", __name__), "outbox IngestionOutbox OutboxOperation"),
    (lambda: _crawler_import_module(".year_signals", __name__), "year_signals YearSignalSeries YearSignalDelta"),
    (lambda: _crawler_import_module(".decade_signals", __name__), "decade_signals DecadeSignalSeries DecadeSignalDelta"),
    (lambda: _crawler_import_module(".regimes", __name__), "regimes RegimeDetector Regime ChangePoint"),
    (lambda: _crawler_import_module(".historical_bias", __name__), "historical_bias HistoricalBiasAnalyzer HistoricalBias"),
    (lambda: _crawler_import_module(".regime_trajectory", __name__), "regime_trajectory RegimeTransition classify_regime_transitions"),
    (lambda: _crawler_import_module(".contradiction_history", __name__), "contradiction_history ContradictionPersistence contradiction_persistence persistent_contestation"),
    (lambda: _crawler_import_module(".session", __name__), "session ResearchSession SessionLimits"),
    (lambda: _crawler_import_module(".recrawl", __name__), "recrawl RecrawlItem RecrawlScheduler"),
    (lambda: _crawler_import_module(".knowledge_bridge", __name__), "knowledge_bridge CanonicalKnowledgeBridge KnowledgeBridgeReceipt"),
    (lambda: _crawler_import_module(".traps", __name__), "traps TrapDecision TrapGuard"),
    (lambda: _crawler_import_module(".leases", __name__), "leases Lease SqliteLeaseStore"),
    (lambda: _crawler_import_module(".mime", __name__), "mime ExtractedPayload MimeExtractor"),
    (lambda: _crawler_import_module(".retrieval_bridge", __name__), "retrieval_bridge CanonicalRetrievalBridge RetrievalBridgeReceipt"),
    (lambda: _crawler_import_module(".claiming", __name__), "claiming ClaimedWork FrontierClaimer"),
    (lambda: _crawler_import_module(".content_credentials", __name__), "content_credentials CredentialObservation credential_trust_delta"),
    (lambda: _crawler_import_module(".dns_binding", __name__), "dns_binding ResolvedTarget resolve_target peer_is_planned"),
    (lambda: _crawler_import_module(".durable_frontier", __name__), "durable_frontier DurableClaim DurableFrontier"),
    (lambda: _crawler_import_module(".content_coding", __name__), "content_coding"),
    (lambda: _crawler_import_module(".bound_http", __name__), "bound_http SocketBoundFetcher BoundConnectionError"),
), public=True)

# Preserve the historical distinction between wildcard and named exports.
_register_exports((
    (lambda: _crawler_import_module(".temporal_semantics", __name__), "temporal_semantics TemporalSemantics infer_temporal_semantics"),
    (lambda: _crawler_import_module(".uncertainty", __name__), "uncertainty Interval deterministic_bootstrap polarity_uncertainty"),
    (lambda: _crawler_import_module(".lag_signals", __name__), "lag_signals LagSignal lag_scan"),
    (lambda: _crawler_import_module(".active_research", __name__), "active_research AcquisitionTarget plan_acquisition"),
    (lambda: _crawler_import_module(".bitemporal", __name__), "bitemporal BitemporalFact"),
    (lambda: _crawler_import_module(".temporal_scope", __name__), "temporal_scope TemporalScope filter_temporal"),
    (lambda: _crawler_import_module(".acquisition_queries", __name__), "acquisition_queries AcquisitionQuery synthesize_acquisition_queries"),
    (lambda: _crawler_import_module(".regime_assurance", __name__), "regime_assurance ChangePointDecision gate_change_points"),
    (lambda: _crawler_import_module(".citation_lineage", __name__), "citation_lineage CitationEdge extract_citation_edges citation_dependence"),
    (lambda: _crawler_import_module(".calibration", __name__), "calibration CalibrationReport calibration_report"),
    (lambda: _crawler_import_module(".counterfactual", __name__), "counterfactual EvidenceInfluence leave_one_out_influence"),
    (lambda: _crawler_import_module(".evidence_revision", __name__), "evidence_revision RevisionReceipt revision_receipt"),
    (lambda: _crawler_import_module(".shapley", __name__), "shapley SourceAttribution approximate_shapley"),
    (lambda: _crawler_import_module(".stopping", __name__), "stopping ResearchStopDecision decide_research_stop"),
    (lambda: _crawler_import_module(".temporal_retrieval", __name__), "temporal_retrieval TemporalFragment TemporalRetrievalCatalog"),
    (lambda: _crawler_import_module(".value_of_information", __name__), "value_of_information ResearchAction ActionValue rank_actions"),
    (lambda: _crawler_import_module(".sequential_evidence", __name__), "sequential_evidence SequentialDecision sequential_bernoulli"),
    (lambda: _crawler_import_module(".source_quality", __name__), "source_quality SourcePosterior update_source_quality conservative_quality"),
    (lambda: _crawler_import_module(".research_state", __name__), "research_state ResearchStateStore"),
    (lambda: _crawler_import_module(".information_gain", __name__), "information_gain InformationGain binary_entropy expected_binary_information_gain"),
    (lambda: _crawler_import_module(".dependence_trust", __name__), "dependence_trust ClusterTrust dependence_adjusted_trust"),
    (lambda: _crawler_import_module(".action_learning", __name__), "action_learning ActionEconomics update_action_economics"),
    (lambda: _crawler_import_module(".research_learning", __name__), "research_learning ResearchLearningStore"),
    (lambda: _crawler_import_module(".research_controller", __name__), "research_controller ControllerCandidate ControllerChoice choose_next_action"),
    (lambda: _crawler_import_module(".dragon_events", __name__), "dragon_events DragonCrawlEvent DragonEventStream"),
    (lambda: _crawler_import_module(".dragon_visual_state", __name__), "dragon_visual_state DragonVisualState visual_state"),
    (lambda: _crawler_import_module(".dragon_observer", __name__), "dragon_observer DragonCrawlObserver"),
    (lambda: _crawler_import_module(".dragon_graph", __name__), "dragon_graph CrawlGraphNode CrawlGraphEdge CrawlGraphProjection"),
), public=False)

# This function shares its module name. Bind it explicitly so importing a
# sibling first cannot leave the module in place of the public callable.
from .source_dependence import DependenceEdge, source_dependence, independent_host_count

# Lazy exported crawler-to-generation spine: keep durable crawler imports independent
# of the native model runtime and the optional external-generation boundary.
_SPINE_EXPORTS = {
    "CrawlRetrievalBridgeError": ".evidence_retrieval_bridge",
    "CrawlRetrievalRecord": ".evidence_retrieval_bridge",
    "bridge_crawl_document": ".evidence_retrieval_bridge",
    "CrawlContextBundle": ".context_bridge",
    "compile_crawl_context": ".context_bridge",
    "EvidenceGenerationError": ".generation_bridge",
    "EvidenceGenerationReceipt": ".generation_bridge",
    "EvidenceGenerationResult": ".generation_bridge",
    "generate_from_crawl_context": ".generation_bridge",
    "AssurancePolicy": ".dragon_provenance_assurance",
    "ProvenanceAssurance": ".dragon_provenance_assurance",
    "SourceCluster": ".dragon_provenance_assurance",
    "ClusterHoldout": ".dragon_provenance_assurance",
    "ResearchNextAction": ".dragon_provenance_assurance",
    "assure_crawler_evidence": ".dragon_provenance_assurance",
    "CustodyPromotionReview": ".dragon_provenance_promotion",
    "assess_custodied_promotion": ".dragon_provenance_promotion",
    "CapturedSource": ".dragon_crawl_custody",
    "LocatedReading": ".dragon_crawl_custody",
    "CrawlCustodyBundle": ".dragon_crawl_custody",
    "CustodyPolicy": ".dragon_crawl_custody",
    "CapturedCrawlReview": ".dragon_crawl_custody",
    "bind_crawl_evidence": ".dragon_crawl_custody",
    "assure_captured_crawl": ".dragon_crawl_custody",
    "SourceChange": ".dragon_crawl_revision",
    "ReadingDisposition": ".dragon_crawl_revision",
    "SourceRevisionDelta": ".dragon_crawl_revision",
    "ReadingRevalidation": ".dragon_crawl_revision",
    "RevisionRevalidation": ".dragon_crawl_revision",
    "compare_crawl_revisions": ".dragon_crawl_revision",
    "revision_report_fingerprint": ".dragon_crawl_revision",
    "RevisionEntry": ".dragon_revision_journal",
    "RevisionJournal": ".dragon_revision_journal",
    "RightsGrant": ".dragon_mission_quality",
    "TextRisk": ".dragon_mission_quality",
    "TextSpan": ".dragon_mission_quality",
    "RankedPassage": ".dragon_mission_quality",
    "DuplicateGroup": ".dragon_mission_quality",
    "InformationQuality": ".dragon_mission_quality",
    "require_training_grant": ".dragon_mission_quality",
    "scan_untrusted_instructions": ".dragon_mission_quality",
    "mask_personal_data": ".dragon_mission_quality",
    "segment_passages": ".dragon_mission_quality",
    "rank_query_passages": ".dragon_mission_quality",
    "exact_revision_groups": ".dragon_mission_quality",
    "near_duplicate_groups": ".dragon_mission_quality",
    "measure_information_quality": ".dragon_mission_quality",
    "locate_uncertainty_cues": ".dragon_mission_quality",
    "extract_citation_candidates": ".dragon_mission_quality",
    "CuratedFragment": ".dragon_mission_token_feed",
    "EncodedFragment": ".dragon_mission_token_feed",
    "TokenWindow": ".dragon_mission_token_feed",
    "DatasetAssignment": ".dragon_mission_token_feed",
    "YearTaggedWindow": ".dragon_mission_token_feed",
    "TrainingManifest": ".dragon_mission_token_feed",
    "curate_training_fragment": ".dragon_mission_token_feed",
    "encode_verified_tokens": ".dragon_mission_token_feed",
    "pack_token_windows": ".dragon_mission_token_feed",
    "assign_dependency_splits": ".dragon_mission_token_feed",
    "balance_decade_windows": ".dragon_mission_token_feed",
    "compile_training_manifest": ".dragon_mission_token_feed",
    "AcquisitionCandidate": ".dragon_mission_scheduler",
    "PrioritizedAcquisition": ".dragon_mission_scheduler",
    "HostDispatch": ".dragon_mission_scheduler",
    "RecrawlSource": ".dragon_mission_scheduler",
    "RecrawlDue": ".dragon_mission_scheduler",
    "MissionStopDecision": ".dragon_mission_scheduler",
    "rank_acquisition_candidates": ".dragon_mission_scheduler",
    "allocate_host_dispatches": ".dragon_mission_scheduler",
    "plan_adaptive_recrawls": ".dragon_mission_scheduler",
    "decide_mission_stop": ".dragon_mission_scheduler",
    "MissionCapability": ".dragon_mission_catalog",
    "CAPABILITY_CATALOG": ".dragon_mission_catalog",
    "resolve_mission_capability": ".dragon_mission_catalog",
    "describe_mission_capabilities": ".dragon_mission_catalog",
    "GameSource": ".game_knowledge_acquisition",
    "KnowledgePassage": ".game_knowledge_acquisition",
    "GameParameter": ".game_knowledge_acquisition",
    "EngineSymbol": ".game_knowledge_acquisition",
    "plan_game_research": ".game_knowledge_acquisition",
    "discover_game_research": ".game_knowledge_acquisition",
    "prioritize_game_sources": ".game_knowledge_acquisition",
    "queue_game_sources": ".game_knowledge_acquisition",
    "acquire_game_documents": ".game_knowledge_acquisition",
    "acquire_game_batch": ".game_knowledge_acquisition",
    "GameAcquisitionBatch": ".game_knowledge_acquisition",
    "GameKnowledgeIndexingError": ".game_builder_knowledge_runtime",
    "extract_game_sections": ".game_knowledge_acquisition",
    "extract_game_mechanics": ".game_knowledge_acquisition",
    "extract_engine_symbols": ".game_knowledge_acquisition",
    "extract_game_parameters": ".game_knowledge_acquisition",
    "extract_design_guidance": ".game_knowledge_acquisition",
    "official_game_documentation": ".game_knowledge_acquisition",
    "enqueue_official_game_docs": ".game_knowledge_acquisition",
    "GameKnowledgeHit": ".game_knowledge_index",
    "ContradictionCandidate": ".game_knowledge_index",
    "KnowledgeGap": ".game_knowledge_index",
    "GameKnowledgeIndex": ".game_knowledge_index",
    "GameBlueprint": ".game_knowledge_design",
    "LevelMetrics": ".game_knowledge_design",
    "propose_game_blueprint": ".game_knowledge_design",
    "select_game_mechanics": ".game_knowledge_design",
    "resolve_mechanic_dependencies": ".game_knowledge_design",
    "budget_game_mechanics": ".game_knowledge_design",
    "design_player_physics": ".game_knowledge_design",
    "design_level_geometry": ".game_knowledge_design",
    "estimate_jump_reach": ".game_knowledge_design",
    "find_level_route": ".game_knowledge_design",
    "populate_game_level": ".game_knowledge_design",
    "analyze_level_playability": ".game_knowledge_design",
    "CompiledGame": ".game_playable_builder",
    "compile_scene_entities": ".game_playable_builder",
    "compile_tile_collision": ".game_playable_builder",
    "compile_input_controls_js": ".game_playable_builder",
    "compile_physics_system_js": ".game_playable_builder",
    "compile_enemy_behaviors_js": ".game_playable_builder",
    "compile_gameplay_system_js": ".game_playable_builder",
    "compile_camera_system_js": ".game_playable_builder",
    "compile_rendering_system_js": ".game_playable_builder",
    "build_playable_web_game": ".game_playable_builder",
    "export_playable_game_archive": ".game_playable_builder",
    "GodotProject": ".game_godot_export",
    "compile_godot_project": ".game_godot_export",
    "export_godot_game_archive": ".game_godot_export",
    "GameKnowledgeBuild": ".game_builder_knowledge_runtime",
    "KnowledgeDrivenGameBuilder": ".game_builder_knowledge_runtime",
    "import_research_captures": ".game_builder_cli",
}

# Expand the public knowledge-to-game-building API with one hundred
# introspectable, *implemented* capabilities; modules remain lazy-loaded.
from .game_scale_catalog import MILESTONES as GAME_SCALE_MILESTONES
from .game_scale_catalog import game_milestone_by_number, grouped_game_milestones
_SPINE_EXPORTS.update({
    milestone.operation: milestone.module for milestone in GAME_SCALE_MILESTONES
})
_SPINE_EXPORTS.update({
    "generate_level_studio": ".game_scale_studio",
    "EnhancedGame": ".game_scale_integration",
    "build_enhanced_game": ".game_scale_integration",
    "Room": ".game_scale_world",
    "WorldRegion": ".game_scale_world",
    "AgentIntent": ".game_scale_npc_ai",
    "Weapon": ".game_scale_combat",
    "Fighter": ".game_scale_combat",
    "Projectile": ".game_scale_combat",
    "Status": ".game_scale_combat",
    "Item": ".game_scale_economy",
    "Inventory": ".game_scale_economy",
    "Recipe": ".game_scale_economy",
    "TradingPost": ".game_scale_economy",
    "Quest": ".game_scale_story",
    "Objective": ".game_scale_story",
    "QuestProgress": ".game_scale_story",
    "StoryState": ".game_scale_story",
    "DialogueNode": ".game_scale_story",
    "DialogueChoice": ".game_scale_story",
    "Sprite": ".game_scale_assets",
    "PlayBalance": ".game_scale_balancing",
    "EditorHistory": ".game_scale_editor",
    "open_editor_history": ".game_scale_editor",
    "record_editor_edit": ".game_scale_editor",
    "LearningStep": ".game_scale_research",
    "Campaign": ".game_scale_campaign",
    "Chapter": ".game_scale_campaign",
    "HeroProgress": ".game_scale_campaign",
    "decode_campaign_save": ".game_scale_campaign",
    "restore_story_slot": ".game_scale_story",
    "render_campaign_hub": ".game_scale_campaign_hub",
    "export_interactive_campaign": ".game_scale_campaign_hub",
    "GameplayEvent": ".game_scale_feedback",
    "SessionFeedback": ".game_scale_feedback",
    "PlayerTuning": ".game_scale_feedback",
    "decode_play_sessions": ".game_scale_feedback",
    "analyze_player_feedback": ".game_scale_feedback",
    "tune_game_from_feedback": ".game_scale_feedback",
    "instrument_playable_telemetry": ".game_scale_feedback",
})

def _load_trusted_crawler_module(target: str):
    """Keep lazy crawler imports within the statically reviewed export catalog."""
    if target == ".context_bridge":
        return _crawler_import_module(".context_bridge", __name__)
    if target == ".dragon_crawl_custody":
        return _crawler_import_module(".dragon_crawl_custody", __name__)
    if target == ".dragon_crawl_revision":
        return _crawler_import_module(".dragon_crawl_revision", __name__)
    if target == ".dragon_mission_catalog":
        return _crawler_import_module(".dragon_mission_catalog", __name__)
    if target == ".dragon_mission_quality":
        return _crawler_import_module(".dragon_mission_quality", __name__)
    if target == ".dragon_mission_scheduler":
        return _crawler_import_module(".dragon_mission_scheduler", __name__)
    if target == ".dragon_mission_token_feed":
        return _crawler_import_module(".dragon_mission_token_feed", __name__)
    if target == ".dragon_provenance_assurance":
        return _crawler_import_module(".dragon_provenance_assurance", __name__)
    if target == ".dragon_provenance_promotion":
        return _crawler_import_module(".dragon_provenance_promotion", __name__)
    if target == ".dragon_revision_journal":
        return _crawler_import_module(".dragon_revision_journal", __name__)
    if target == ".evidence_retrieval_bridge":
        return _crawler_import_module(".evidence_retrieval_bridge", __name__)
    if target == ".game_builder_cli":
        return _crawler_import_module(".game_builder_cli", __name__)
    if target == ".game_builder_knowledge_runtime":
        return _crawler_import_module(".game_builder_knowledge_runtime", __name__)
    if target == ".game_godot_export":
        return _crawler_import_module(".game_godot_export", __name__)
    if target == ".game_knowledge_acquisition":
        return _crawler_import_module(".game_knowledge_acquisition", __name__)
    if target == ".game_knowledge_design":
        return _crawler_import_module(".game_knowledge_design", __name__)
    if target == ".game_knowledge_index":
        return _crawler_import_module(".game_knowledge_index", __name__)
    if target == ".game_playable_builder":
        return _crawler_import_module(".game_playable_builder", __name__)
    if target == ".game_scale_assets":
        return _crawler_import_module(".game_scale_assets", __name__)
    if target == ".game_scale_balancing":
        return _crawler_import_module(".game_scale_balancing", __name__)
    if target == ".game_scale_campaign":
        return _crawler_import_module(".game_scale_campaign", __name__)
    if target == ".game_scale_campaign_hub":
        return _crawler_import_module(".game_scale_campaign_hub", __name__)
    if target == ".game_scale_combat":
        return _crawler_import_module(".game_scale_combat", __name__)
    if target == ".game_scale_economy":
        return _crawler_import_module(".game_scale_economy", __name__)
    if target == ".game_scale_editor":
        return _crawler_import_module(".game_scale_editor", __name__)
    if target == ".game_scale_feedback":
        return _crawler_import_module(".game_scale_feedback", __name__)
    if target == ".game_scale_integration":
        return _crawler_import_module(".game_scale_integration", __name__)
    if target == ".game_scale_npc_ai":
        return _crawler_import_module(".game_scale_npc_ai", __name__)
    if target == ".game_scale_research":
        return _crawler_import_module(".game_scale_research", __name__)
    if target == ".game_scale_story":
        return _crawler_import_module(".game_scale_story", __name__)
    if target == ".game_scale_studio":
        return _crawler_import_module(".game_scale_studio", __name__)
    if target == ".game_scale_world":
        return _crawler_import_module(".game_scale_world", __name__)
    if target == ".generation_bridge":
        return _crawler_import_module(".generation_bridge", __name__)
    raise ImportError("unregistered crawler export module")



def __dir__():
    return sorted(set(globals()) | set(_CRAWLER_EXPORTS) | set(_SPINE_EXPORTS))


def __getattr__(name: str):
    entry = _CRAWLER_EXPORTS.get(name)
    if entry is not None:
        load, symbol = entry
        module = load()
        value = module if symbol is None else getattr(module, symbol)
        globals()[name] = value
        return value
    target = _SPINE_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    result = getattr(_load_trusted_crawler_module(target), name)
    globals()[name] = result
    return result

__all__ += list(_SPINE_EXPORTS)
