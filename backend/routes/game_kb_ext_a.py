"""Compatibility imports for the shared Snowball stage implementations."""

from routes.game_kb_extended import (
    _NEW_FORGES,
    _forge_quality as _forge_quality,
    _forge_tuning as _forge_tuning,
    _forge_critters as _forge_critters,
    _forge_nature as _forge_nature,
    _kb_context as _kb_context,
    _game_brief as _game_brief,
    _store as _store,
    _now as _now,
    _QUALITY_SYS as _QUALITY_SYS,
    _TUNING_SYS as _TUNING_SYS,
    _CRITTER_SYS as _CRITTER_SYS,
    _NATURE_SYS as _NATURE_SYS,
)

EXTENDED_STAGES_A = ['critters', 'nature', 'quality', 'tuning']
_A_FORGES = {name: _NEW_FORGES[name] for name in EXTENDED_STAGES_A}
