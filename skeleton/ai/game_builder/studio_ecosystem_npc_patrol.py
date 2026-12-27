"""Deterministic short-patrol NPCs backed by original cast documents.

Produces actual world coordinates, on-map patrol actions and local knowledge
for a 2D source-authored prototype. These do not claim full sentient agent AI,
voice synthesis, independently validated dialogue or native genre behavior.
"""
from __future__ import annotations

from collections import deque
from hashlib import sha256
from typing import Any, Mapping

from .studio_ecosystem_quest import StudioQuestError
from .studio_ecosystem_walkable import playable_world_source


def cast_patrols(documents: Mapping[str, Any]) -> dict[str,object]:
    world=playable_world_source(documents)
    cast=documents.get("cast")
    if (not isinstance(cast,dict) or cast.get("project_id")!=world["project_id"]
            or cast.get("release_certified") is not False):
        raise StudioQuestError("cast identity and release boundary required")
    support=cast.get("support")
    if not isinstance(support,list) or not support:
        raise StudioQuestError("missing original NPC cast")
    unique=set()
    actors=[]
    tx,ty=world["target"]
    spawn=tuple(world["spawn"])
    for actor in support:
        if not isinstance(actor,dict):
            raise StudioQuestError("invalid NPC cast entry")
        aid,name,knows=actor.get("id"),actor.get("name"),actor.get("knows")
        if (not isinstance(aid,str) or not aid.strip() or aid in unique
                or not isinstance(name,str) or not name.strip()
                or max(len(aid),len(name))>1024):
            raise StudioQuestError("invalid original NPC identity or knowledge")
        unique.add(aid)
        # The catalog includes rivals with plans but no dialogue knowledge.
        # They remain in the cast. Never treat a goal as testimony.
        if "knows" not in actor and set(actor) in (
            {"id", "name", "role", "organization", "goal", "relationship"},
            {"id", "name", "role", "wants", "condition"},
            {"id", "name", "affiliation", "agenda", "trust"},
        ):
            if any(type(v) is not str or not v.strip() or len(v)>1024 for v in actor.values()):
                raise StudioQuestError("invalid non-speaking character")
            continue
        if (not isinstance(knows,str) or not knows.strip() or len(knows)>1024
                or {"goal", "wants", "agenda"}.intersection(actor)):
            raise StudioQuestError("invalid original NPC identity or knowledge")
        patrols=[]
        for scene_index,rows in enumerate(world["maps"]):
            reachable={spawn}
            queue=deque([spawn])
            while queue:
                x,y=queue.popleft()
                for nx,ny in ((x+1,y),(x-1,y),(x,y+1),(x,y-1)):
                    if (0<=nx<world["width"] and 0<=ny<world["height"]
                            and rows[ny][nx]=="." and (nx,ny) not in reachable):
                        reachable.add((nx,ny));queue.append((nx,ny))
            candidates=sorted((x,y) for x,y in reachable
                              if (x,y)!=spawn and abs(x-tx)+abs(y-ty)>1)
            if len(candidates)<2:
                raise StudioQuestError("insufficient reachable NPC patrol surface")
            seed=sha256((world["source_digest"]+aid+str(scene_index)).encode("utf-8")).digest()
            start=candidates[int.from_bytes(seed[:4],"big")%len(candidates)]
            adjacent=sorted((nx,ny) for nx,ny in (
                (start[0]+1,start[1]),(start[0]-1,start[1]),
                (start[0],start[1]+1),(start[0],start[1]-1)
            ) if (nx,ny) in reachable)
            if not adjacent:
                raise StudioQuestError("NPC patrol cannot reach adjacent cells")
            end=adjacent[int.from_bytes(seed[4:8],"big")%len(adjacent)]
            patrols.append([list(start),list(end)])
        actors.append({"id":aid,"name":name,"knows":knows,
                       "patrol":patrols[0],"patrol_by_stage":patrols})
    if not actors:
        raise StudioQuestError("missing original NPC knowledge")
    return {"schema":"skeleton.game_builder.source_npc_patrol.v1",
            "project_id":world["project_id"],
            "source_digest":world["source_digest"],
            "actors":actors,"deterministic_local_patrol":True,
            "autonomous_agent_verified":False,
            "release_certified":False}


def inspect_npc_contact(documents: Mapping[str, Any], *,
                        npc_id: str, player_position: tuple[int,int],
                        accepted_moves: int, scene_index: int = 0,
                        authorized: bool) -> dict[str,object]:
    if not authorized:
        raise PermissionError("NPC contact requires operator authorization")
    if (not isinstance(player_position,tuple) or len(player_position)!=2
            or any(type(c) is not int for c in player_position)
            or type(accepted_moves) is not int or accepted_moves<0):
        raise StudioQuestError("invalid NPC position/movement clock")
    actors=cast_patrols(documents)
    actor=next((x for x in actors["actors"] if x["id"]==npc_id),None)
    if actor is None:
        raise StudioQuestError("unregistered NPC")
    if type(scene_index) is not int or not 0<=scene_index<len(actor["patrol_by_stage"]):
        raise StudioQuestError("invalid authored NPC scene")
    position=actor["patrol_by_stage"][scene_index][accepted_moves%2]
    if (abs(player_position[0]-position[0])+
            abs(player_position[1]-position[1])>1):
        raise StudioQuestError("NPC is not within conversation proximity")
    return {"schema":"skeleton.game_builder.local_npc_contact.v1",
            "project_id":actors["project_id"],"npc_id":npc_id,
            "patrol_position":position,"authored_knowledge":actor["knows"],
            "local_contact_available":True,"real_dialogue_performed":False,
            "release_certified":False}
