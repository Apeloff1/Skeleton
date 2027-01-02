"""Compatibility imports for the shared Snowball stage implementations."""

from routes.game_kb_extended import (
    _NEW_FORGES,
    _forge_realism as _forge_realism,
    _forge_fine_mechanics as _forge_fine_mechanics,
    _forge_movement as _forge_movement,
    _forge_city as _forge_city,
    _REALISM_SYS as _REALISM_SYS,
    _FINEMECH_SYS as _FINEMECH_SYS,
    _MOVEMENT_SYS as _MOVEMENT_SYS,
    _CITY_SYS as _CITY_SYS,
)

EXTENDED_STAGES_B = ['city', 'fine_mechanics', 'movement', 'realism']
_B_FORGES = {name: _NEW_FORGES[name] for name in EXTENDED_STAGES_B}
