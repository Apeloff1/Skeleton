"""Self-contained graphical game level studio built from a playable blueprint.

Users edit, preview, undo/redo, inspect route validity, load/export JSON and
download a complete standalone HTML build. No server or subscription required.
"""
from __future__ import annotations
import json
import re
from dataclasses import replace
from hashlib import sha256

from .game_knowledge_design import GameBlueprint
from .game_playable_builder import build_playable_web_game

MAP_SCHEMA = "skeleton.original.level_editor.v2"
MAP_LIMIT = 64 * 1024


def studio_map(blueprint: GameBlueprint, *, source_blueprint: str | None = None) -> dict:
    """Only tile data is editable. Controls, physics and permissions come from the reviewed source."""
    return {"schema": MAP_SCHEMA, "title": blueprint.title, "genre": blueprint.genre,
            "source_blueprint": source_blueprint or blueprint.fingerprint, "grid": blueprint.grid}


def apply_studio_map(blueprint: GameBlueprint, payload: bytes) -> GameBlueprint:
    """Validate a bounded editor export against a fresh, locally generated base."""
    from .game_scale_npc_ai import navigation_reachable

    def unique(pairs):
        result = {}
        for k, v in pairs:
            if k in result:
                raise ValueError("duplicate map field")
            result[k] = v
        return result

    if type(payload) is not bytes or not 0 < len(payload) <= MAP_LIMIT:
        raise ValueError("invalid map size")
    try:
        entry = json.loads(payload.decode("utf-8"), object_pairs_hook=unique)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise ValueError("invalid map JSON") from exc
    expected = studio_map(blueprint)
    if (type(entry) is not dict or entry.keys() != expected.keys()
            or any(entry[k] != v for k, v in expected.items() if k != "grid")):
        raise ValueError("map source differs")
    rows = entry["grid"]
    if (type(rows) is not list or len(rows) != blueprint.height or
            any(type(r) is not str or len(r) != blueprint.width or set(r) - set("#.PCGE^") for r in rows)):
        raise ValueError("map dimensions or tile data invalid")
    text = "".join(rows)
    if (text.count("P") != 1 or text.count("G") != 1 or text.count("C") > 40
            or text.count("E") > 12 or text.count("^") > 128):
        raise ValueError("map entities outside allowed limits")
    # Require a path through non-damaging cells. This is a grid check, not a jump simulation.
    start_y, start_x = divmod(text.index("P"), blueprint.width)
    reachable = navigation_reachable(tuple(r.replace("^", "#") for r in rows), (start_x, start_y))
    required = "GCE" if blueprint.genre == "action" else "GC"
    if any(tile in required and (x, y) not in reachable
           for y, row in enumerate(rows) for x, tile in enumerate(row)):
        raise ValueError("unreachable objective")
    if tuple(rows) == blueprint.grid:
        return blueprint
    digest = sha256(json.dumps(entry, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return replace(blueprint, grid=tuple(rows), fingerprint=digest)


def generate_level_studio(blueprint: GameBlueprint, *, game_html: str | None = None,
                          source_blueprint: str | None = None) -> str:
    game=game_html or build_playable_web_game(blueprint).html
    initial=json.dumps({
        **studio_map(blueprint, source_blueprint=source_blueprint),
        "width":blueprint.width,"height":blueprint.height,
    },ensure_ascii=True).replace("<","\\u003c").replace(">","\\u003e").replace("&","\\u0026")
    template=json.dumps(game,ensure_ascii=True).replace("<","\\u003c").replace(">","\\u003e").replace("&","\\u0026")
    page=r'''<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Dragon · Level Studio</title>
<style>
:root{color-scheme:dark;font:16px system-ui}
*{box-sizing:border-box}body{margin:0;color:#ebf5ff;background:#101925}
header{padding:16px 24px;background:#1c293a;display:flex;flex-wrap:wrap;
align-items:center;gap:12px;border-bottom:1px solid #426080}
header h1{margin:0;font-size:20px;margin-right:auto}
button,select{background:#314c68;color:#fff;border:1px solid #789ac1;
padding:10px;border-radius:8px;font:inherit;cursor:pointer}
button:hover{background:#42698a}
button:disabled{opacity:.48;cursor:default}
#preview,#save-html{background:#96ebcc;color:#062b30;font-weight:650}
#preview:hover,#save-html:hover{background:#c9ffe5}
.label{display:block;color:#a8e6df;letter-spacing:.12em;font-size:.75rem;text-transform:uppercase}
#project{overflow-wrap:anywhere;margin-bottom:0}
#summary{font-size:.88rem;color:#f4d395}
.toolbar{align-items:center}
.toolbar label{font-size:.9rem}
#viewport{overflow:auto;max-height:55vh;border-radius:8px;background:#091a27}
canvas{display:block;margin:auto;cursor:crosshair}
canvas:focus-visible{outline:2px solid #ffcb76;outline-offset:-2px}
#viewport.zoom canvas{max-width:none}
#stats,#stale{margin:8px 0;color:#f4d395;font-size:.9rem}
#stale{min-height:1.5em}
#status{overflow-wrap:anywhere}
@media(max-width:540px){header{padding:12px}header h1{width:100%}button,select{padding:8px;font-size:.9rem}}

button:focus-visible,select:focus-visible{outline:3px solid #e6cb71}
main{display:grid;grid-template-columns:minmax(320px,1fr) minmax(320px,1fr);
gap:14px;padding:14px}
article{background:#1b2a3c;border-radius:12px;padding:16px;min-width:0}
h2{margin-top:0;font-size:18px}
canvas{background:#0d1725;border:1px solid #6684a0;max-width:100%;
image-rendering:pixelated;touch-action:none}
iframe{width:100%;height:440px;border:1px solid #6684a0;border-radius:8px;background:#101827}
.toolbar{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:12px}
#status{margin-top:9px;font-size:14px;min-height:22px;color:#b3dcff}
.info{font-size:14px;color:#b9c9d6;line-height:1.5}
@media(max-width:900px){main{grid-template-columns:1fr}}
</style></head><body>
<header><h1><span class="label">Dragon · Original Game Studio</span><span id="project"></span></h1>
<button id="undo">Undo</button><button id="redo">Redo</button>
<button id="preview">Play Preview</button><button id="save-html">Export Game HTML</button>
<button id="save-json">Export Map</button>
<button id="load-json">Import Map</button>
<input id="file" type="file" accept=".json,application/json" hidden>
</header><main>
<article><h2>Interactive Level Editor</h2>
<p id="summary"></p>
<div class="toolbar"><label for="tool">Brush </label>
<select id="tool">
<option value="#">Solid Wall</option><option value=".">Open Space</option>
<option value="C">Collectible</option><option value="E">Enemy</option>
<option value="^">Hazard</option><option value="P">Player Start</option>
<option value="G">Goal</option>
</select>
<label for="mode">Mode </label><select id="mode">
<option value="paint">Paint</option><option value="fill">Flood Fill</option>
</select>
</div>
<div class="toolbar">
<button id="flip">Mirror map</button><button id="restore">Reset map</button>
<label><input type="checkbox" id="path" checked> Show route</label>
<label><input type="checkbox" id="zoom"> Full size</label>
</div>
<div id="viewport"><canvas id="editor" aria-label="Editable game-level tile grid" aria-describedby="help" tabindex="0"></canvas></div>
<div id="stats"></div>
<div id="status" role="status" aria-live="polite"></div>
<p class="info" id="help">Click or drag a brush across the map. With the map focused, use arrow keys to select a tile
and Space to paint. Use Ctrl+Z to undo and Ctrl+Y to redo. Reset and mirroring can be undone.</p>
<p class="info">The line shows a grid route that avoids walls and hazards. Test your jumps and fights in the preview.
Use Export Map to save your changes. Reopen this editor and import the map to continue editing.</p>
</article>
<article><h2>Live Playable Preview</h2>
<div id="stale" role="status"></div>
<iframe title="Original game preview" id="game" sandbox="allow-scripts"></iframe>
<p class="info" id="controls"></p>
<p class="info">Export Game HTML saves your current design as a standalone game. To rebuild a full archive, use
Export Map, then add <code>--map game-level.json</code> to the same Dragon preview command.</p></article>
</main>
<script>
"use strict";
const model=__INITIAL__;
const gameTemplate=__TEMPLATE__;
const canvas=document.getElementById("editor");
const ctx=canvas.getContext("2d");
const W=model.width,H=model.height,S=18;
canvas.width=W*S;canvas.height=H*S;
let grid=model.grid.map(x=>x.split(""));
let history=[snapshot()],cursor=0,dragging=false;
let previewRows="", firstStroke=false, focusX=0, focusY=0;
const el=id=>document.getElementById(id);
el("project").textContent=model.title;
el("summary").textContent=model.genre[0].toUpperCase()+model.genre.slice(1)+"  ·  "+W+" × "+H+" tiles";
el("controls").textContent="Click inside the game. "+(model.genre==="exploration"?
  "Use WASD or arrows to move.":"Use A/D to move and Space to jump.")+
  " J attacks, F shoots, H heals, P pauses and R restarts.";
const colors={"#":"#506985",".":"#122438","P":"#70bbff",
 "G":"#83eab3","C":"#ffd46b","E":"#ef7988","^":"#c9546f"};
const message=(text,bad=false)=>{
  const el=document.getElementById("status");
  el.textContent=text;el.style.color=bad?"#ffc1c6":"#b3dcff";
};
function snapshot(){return grid.map(row=>row.join(""))}
function coordinates(event){
  const bounds=canvas.getBoundingClientRect();
  return [Math.floor((event.clientX-bounds.left)*W/bounds.width),
          Math.floor((event.clientY-bounds.top)*H/bounds.height)];
}
function find(symbol){
  for(let y=0;y<H;y++)for(let x=0;x<W;x++)if(grid[y][x]===symbol)return [x,y];
  return null;
}
function route(){
  const start=find("P"),goal=find("G");
  if(!start||!goal)return null;
  const index=(x,y)=>y*W+x;
  const origin=index(...start),end=index(...goal);
  const q=[origin],parent=new Map([[origin,-1]]);
  for(let i=0;i<q.length;i++){
    const old=q[i],x=old%W,y=Math.floor(old/W);
    for(const [dx,dy] of [[0,-1],[-1,0],[1,0],[0,1]]){
      const nx=x+dx,ny=y+dy,id=index(nx,ny);
      if(nx<0||nx>=W||ny<0||ny>=H||"#^".includes(grid[ny][nx])||parent.has(id))continue;
      q.push(id);parent.set(id,old);
    }
  }
  if(!parent.has(end))return null;
  const tiles=[];
  for(let k=end;k!==-1;k=parent.get(k))tiles.push([k%W,Math.floor(k/W)]);
  return {tiles,parent};
}
function problem(){
  const text=snapshot().join("");
  const count=tile=>text.split(tile).length-1;
  if(count("P")!==1||count("G")!==1)return "Place exactly one player start and one goal.";
  if(count("C")>40||count("E")>12||count("^")>128)return "Use at most 40 collectibles, 12 enemies and 128 hazards.";
  const result=route();
  if(!result)return "Leave a route to the goal clear of walls and hazards.";
  const required=model.genre==="action"?"CE":"C";
  for(let i=0;i<text.length;i++){
    if(required.includes(text[i])&&!result.parent.has(i))return "Keep the objective at column "+(i%W+1)+", row "+(Math.floor(i/W)+1)+" connected.";
  }
  return "";
}
function redraw(){
  for(let y=0;y<H;y++)for(let x=0;x<W;x++){
    const symbol=grid[y][x];
    ctx.fillStyle=colors[symbol]||"#f0f";ctx.fillRect(x*S,y*S,S-1,S-1);
    if("PGE^".includes(symbol)){
      ctx.fillStyle=symbol==="^"?"#fff":"#142035";
      ctx.font="bold 12px system-ui";ctx.fillText(symbol==="^"?"!":symbol,x*S+4,y*S+13);
    }
    if(symbol==="C"){ctx.fillStyle="#422f15";ctx.fillRect(x*S+7,y*S+7,5,5)}
  }
  const result=route();
  if(result && el("path").checked){
    ctx.save();ctx.strokeStyle="#fff3b6";ctx.lineWidth=2;ctx.setLineDash([5,5]);ctx.beginPath();
    result.tiles.forEach(([x,y],i)=>{
      if(i)ctx.lineTo(x*S+9,y*S+9);else ctx.moveTo(x*S+9,y*S+9)
    });
    ctx.stroke();ctx.restore();
  }
  const rows=snapshot(),text=rows.join("");
  const tokens=text.split("C").length-1,enemies=text.split("E").length-1;
  el("stats").textContent=(result?(result.tiles.length-1)+" grid moves":"No route")+"  ·  "+
    tokens+" collectibles  ·  "+enemies+" enemies  ·  "+(text.split("^").length-1)+" hazards";
  if(model.genre==="action"){
    el("stats").textContent+="  ·  To unlock, collect "+Math.min(4,tokens)+" and defeat "+Math.min(2,enemies);
  }
  el("undo").disabled=cursor===0;el("redo").disabled=cursor+1>=history.length;
  el("restore").disabled=text===model.grid.join("");
  el("stale").textContent=text===previewRows?"Preview matches the editor.":"Unsynced edits. Choose Play Preview to restart with your changes.";
  if(document.activeElement===canvas){
    ctx.strokeStyle="#fff";ctx.lineWidth=2;ctx.strokeRect(focusX*S+1,focusY*S+1,S-3,S-3);
    message("Column "+(focusX+1)+", row "+(focusY+1)+" · "+grid[focusY][focusX]);
  }else message("");
}
function commit(rows){
  const old=grid;grid=rows;
  const reason=problem();
  if(reason){grid=old;message("Edit rejected. "+reason,true);return false}
  const next=snapshot();
  if(next.join("")===old.map(r=>r.join("")).join("")){redraw();return true}
  history=history.slice(0,cursor+1);
  if(dragging&&!firstStroke)history[cursor]=next;
  else history.push(next);
  firstStroke=false;
  if(history.length>200)history.shift();
  cursor=history.length-1;redraw();return true;
}
el("path").onchange=redraw;
el("zoom").onchange=()=>el("viewport").classList.toggle("zoom",el("zoom").checked);
el("restore").onclick=()=>commit(model.grid.map(x=>x.split("")));
el("flip").onclick=()=>commit(grid.map(row=>row.slice().reverse()));
canvas.onfocus=redraw;
canvas.onblur=redraw;
canvas.onkeydown=event=>{
  const delta={ArrowLeft:[-1,0],ArrowRight:[1,0],ArrowUp:[0,-1],ArrowDown:[0,1]};
  if(event.code==="Space"||event.code==="Enter"){
    event.preventDefault();paint(focusX,focusY);return;
  }
  if(!Object.hasOwn(delta,event.code))return;
  event.preventDefault();
  const [dx,dy]=delta[event.code];
  focusX=Math.max(0,Math.min(W-1,focusX+dx));focusY=Math.max(0,Math.min(H-1,focusY+dy));
  const area=el("viewport");
  const scale=canvas.clientWidth/W;
  if(focusX*scale<area.scrollLeft)area.scrollLeft=focusX*scale;
  if((focusX+1)*scale>area.scrollLeft+area.clientWidth)area.scrollLeft=(focusX+1)*scale-area.clientWidth;
  if(focusY*scale<area.scrollTop)area.scrollTop=focusY*scale;
  if((focusY+1)*scale>area.scrollTop+area.clientHeight)area.scrollTop=(focusY+1)*scale-area.clientHeight;
  redraw();
};
function paint(x,y){
  if(x<0||x>=W||y<0||y>=H)return;
  focusX=x;focusY=y;
  const item=document.getElementById("tool").value;
  const rows=grid.map(row=>row.slice());
  const previous=rows[y][x];
  if(item==="P"||item==="G"){
    for(const row of rows)for(let i=0;i<row.length;i++)
      if(row[i]===item)row[i]=".";
  }else if(previous==="P"||previous==="G")return;
  if(document.getElementById("mode").value==="fill"&&item!=="P"&&item!=="G"){
    const source=rows[y][x],q=[[x,y]],seen=new Set();
    while(q.length){
      const [cx,cy]=q.pop(),key=cx+","+cy;
      if(seen.has(key)||cx<0||cy<0||cx>=W||cy>=H||rows[cy][cx]!==source)continue;
      seen.add(key);rows[cy][cx]=item;
      if(seen.size>W*H)return;
      for(const [dx,dy] of [[1,0],[-1,0],[0,1],[0,-1]])
        q.push([cx+dx,cy+dy]);
    }
  }else rows[y][x]=item;
  commit(rows);
}
canvas.addEventListener("pointerdown",event=>{
  if(!event.isPrimary||event.button!==0)return;
  dragging=true;firstStroke=true;canvas.setPointerCapture(event.pointerId);
  paint(...coordinates(event));
});
canvas.addEventListener("pointermove",event=>{
  if(dragging&&document.getElementById("mode").value==="paint")
    paint(...coordinates(event));
});
["pointerup","pointercancel","lostpointercapture"].forEach(kind=>
  canvas.addEventListener(kind,()=>dragging=false));
function undo(){
  if(cursor>0){cursor--;grid=history[cursor].map(x=>x.split(""));redraw()}
}
function redo(){
  if(cursor+1<history.length){cursor++;grid=history[cursor].map(x=>x.split(""));redraw()}
}
document.getElementById("undo").onclick=undo;
document.getElementById("redo").onclick=redo;
document.addEventListener("keydown",event=>{
  if(event.ctrlKey&&event.code==="KeyZ"){event.preventDefault();undo()}
  if(event.ctrlKey&&event.code==="KeyY"){event.preventDefault();redo()}
});
function buildScene(){
  const entities=[],collision=[];
  const roles={P:"player",G:"goal",C:"collectible",E:"enemy",
               "^":"hazard"};
  for(let y=0;y<H;y++){
    const row=[];
    for(let x=0;x<W;x++){
      const marker=grid[y][x];row.push(Number(marker==="#"));
      if(roles[marker])entities.push({id:roles[marker]+"-"+x+"-"+y,
        type:roles[marker],x:x*32,y:y*32,width:32,height:32});
    }collision.push(row);
  }
  return {entities,collision,width:W,height:H};
}
function buildHtml(){
  const scene=buildScene();
  const regex=/const scene=\{[^\n]*\};/;
  const match=gameTemplate.match(regex);
  if(!match)throw Error("Missing game-scene injection point");
  // The fixed executable code is locally generated. Imported scene tiles
  // cannot inject script or alter the functions executing in the preview.
  const baseline=JSON.parse(match[0].slice("const scene=".length,-1));
  const edited=snapshot().join("")!==model.grid.join("");
  if(edited){baseline.blueprint=null;baseline.knowledge_refs=[]}
  const payload=JSON.stringify({...baseline,...scene})
    .replace(/</g,"\\u003c").replace(/>/g,"\\u003e");
  return gameTemplate.replace(regex,()=>"const scene="+payload+";");
}
function refreshPreview(){
  try{
    document.getElementById("game").srcdoc=buildHtml();
    previewRows=snapshot().join("");
    redraw();message("Playable preview refreshed");
  }catch(err){message(err.message,true)}
}
document.getElementById("preview").onclick=refreshPreview;
function download(data,name,mime){
  const blob=new Blob([data],{type:mime});
  const url=URL.createObjectURL(blob);
  const link=document.createElement("a");link.href=url;link.download=name;link.click();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
}
document.getElementById("save-html").onclick=()=>{
  try{download(buildHtml(),"original-game.html","text/html;charset=utf-8")}
  catch(err){message(err.message,true)}
};
document.getElementById("save-json").onclick=()=>{
  download(JSON.stringify({schema:model.schema,title:model.title,genre:model.genre,
    source_blueprint:model.source_blueprint,grid:snapshot()},null,2),"game-level.json","application/json");
};
document.getElementById("load-json").onclick=()=>document.getElementById("file").click();
document.getElementById("file").onchange=async event=>{
  const file=event.target.files?.[0];if(!file)return;
  event.target.value="";
  if(file.size>65536){message("File exceeds size limit",true);return}
  try{
    const content=JSON.parse(await file.text());
    const legacy=content?.schema==="skeleton.original.level_editor.v1";
    if(!legacy && (content?.schema!==model.schema||content.source_blueprint!==model.source_blueprint||
       content.genre!==model.genre))throw Error("Choose a map from the same source project");
    const keys=legacy?["grid","schema","title"]:["genre","grid","schema","source_blueprint","title"];
    if(content.title!==model.title||Object.keys(content).sort().join("|")!==keys.join("|")||
      !Array.isArray(content.grid)||content.grid.length!==H||
      content.grid.some(row=>typeof row!=="string"||row.length!==W||
        /[^#.PCGE^]/.test(row)))throw Error("Invalid map format");
    if(commit(content.grid.map(row=>row.split(""))))message("Map imported. Choose Play Preview to test it.");
  }catch(err){message("Map import rejected: "+err.message,true)}
};
redraw();
refreshPreview();
</script></body></html>'''
    substitutions = {"__INITIAL__": initial, "__TEMPLATE__": template}
    return re.sub("__INITIAL__|__TEMPLATE__", lambda m: substitutions[m[0]], page)
