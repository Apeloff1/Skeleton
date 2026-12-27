"""Authenticated studio command discovery and exact owner-scoped execution."""

import hashlib
import json
import logging
from threading import BoundedSemaphore
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import Field, StrictInt, model_validator

from core.game_studio_tools import execute_studio_command
from routes.game_learning import Request, _call, _scope, _write_scope
from routes.gameforge_auth import get_current_user
from skeleton.jeeves.game_studio_tools import MAX_RESULT, StudioCommand, studio_command_catalog

router = APIRouter(prefix="/game-studio-tools", tags=["Jeeves studio commands"])
log = logging.getLogger(__name__)
_build_slots = BoundedSemaphore(2)


class StudioToolRequest(Request):
    operation: str = Field(min_length=1, max_length=64)
    project_id: str = Field(min_length=1, max_length=128)
    payload: dict[str, Any] = Field(default_factory=dict, max_length=64)

    @model_validator(mode="after")
    def typed_command(self):
        StudioCommand(self.operation, self.project_id, self.payload)
        return self


@router.get("/catalog")
async def catalog(user=Depends(get_current_user)):
    _scope(user)
    return studio_command_catalog()


@router.get("/playtest")
async def playtest(user=Depends(get_current_user)):
    """Manual review criteria only. Never receive game content or observations."""
    _scope(user)
    from skeleton.jeeves.playtest_evidence import playtest_catalog

    return playtest_catalog()


class MechanicPreviewRequest(Request):
    family: str = Field(pattern="^[a-z][a-z0-9_]{0,29}$", max_length=30, strict=True)
    variant: int = Field(ge=1, le=150, strict=True)
    controls: dict[str, StrictInt] = Field(max_length=3)


class MechanicBuildRequest(MechanicPreviewRequest):
    genre: Literal["platformer", "puzzle", "top_down_shooter", "roguelike"]
    # Building requires explicit settings, including families that still accept
    # an empty preset for legacy previews. Jeeves checks each family's ranges.
    controls: dict[
        Annotated[str, Field(pattern="^[a-z][a-z0-9_]{0,29}$")],
        Annotated[StrictInt, Field(ge=-100, le=10000)],
    ] = Field(min_length=1, max_length=3)


@router.get("/mechanics")
def mechanics(user=Depends(get_current_user)):
    """Read-only design options. Import the registry on demand on a worker."""
    _scope(user)
    from skeleton.jeeves.ecosystem.mechanics import mechanic_catalog

    return mechanic_catalog()


@router.post("/mechanics/preview")
def preview_mechanic(body: MechanicPreviewRequest, user=Depends(get_current_user)):
    """Run one local rule with bounded numeric inputs and no project access."""
    _scope(user)
    from skeleton.jeeves.ecosystem.mechanics import InvalidMechanic, mechanic_preview

    try:
        return mechanic_preview(body.family, body.variant, body.controls)
    except InvalidMechanic as exc:
        raise HTTPException(422, detail=str(exc)) from None
    except (ImportError, AttributeError, RuntimeError) as exc:
        raise HTTPException(503, detail="This mechanic is unavailable in this installation.") from exc


@router.post("/mechanics/build")
def build_mechanic(body: MechanicBuildRequest, user=Depends(get_current_user)):
    """Generate a new, unsaved Godot ZIP from one explicit mechanic selection."""
    _write_scope(user)
    # FastAPI runs this synchronous endpoint on a worker. Hold its permit until
    # the actual build finishes, even if the client disconnects.
    if not _build_slots.acquire(blocking=False):
        raise HTTPException(429, "All game builders are busy. Try again shortly.", headers={"Retry-After": "3"})
    try:
        from skeleton.forge.mechanic_game import build_mechanic_game
        from skeleton.jeeves.ecosystem.mechanics import InvalidMechanic

        try:
            game = build_mechanic_game(body.family, body.variant, body.controls, body.genre)
        except InvalidMechanic:
            return JSONResponse({"detail": "Check the mechanic, variant and settings."}, status_code=422)
        if not 0 < game["bytes"] <= 512 * 1024:
            raise ValueError("Mechanic archive exceeds the transfer limit")
        response = JSONResponse(game, headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})
        # The envelope includes base64-encoded bytes and a bounded preview.
        if len(response.body) > 700 * 1024:
            raise ValueError("Mechanic response exceeds the transfer limit")
        return response
    except Exception as exc:
        log.warning("Mechanic game export failed (%s)", type(exc).__name__)
        raise HTTPException(503, "Could not build this game. Check the Forge installation and retry.") from None
    finally:
        _build_slots.release()


@router.post("/execute")
async def execute(body: StudioToolRequest, user=Depends(get_current_user)):
    command = StudioCommand(body.operation, body.project_id, body.payload)
    if (command.operation == "game.studio.curriculum.automation.commit"
            and user.get("role") not in {"editor", "admin"}):
        raise HTTPException(403, detail={
            "code": "jeeves_training_write_denied",
            "message": "A project editor must authorize this exact source change.",
        })
    result = jsonable_encoder(await _call(execute_studio_command(_scope(user), command)))
    raw = json.dumps(
        result, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()
    if len(raw) > MAX_RESULT:
        from core.game_learning import GameLearningError

        async def too_large():
            raise GameLearningError(
                "studio_result_large", "Inspect a smaller studio section or evidence page.", 422
            )

        return await _call(too_large())
    return {
        "schema_version": "skeleton.game.studio_tool_receipt.v1",
        "command_digest": command.digest,
        "operation": command.operation,
        "project_id": command.project_id,
        "result_digest": hashlib.sha256(raw).hexdigest(),
        "result": result,
    }
