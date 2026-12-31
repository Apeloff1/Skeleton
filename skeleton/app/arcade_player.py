"""Render Prism Relay from installed Dragon gameplay code and inert stage data."""
from __future__ import annotations

from base64 import b64encode
from hashlib import sha256
import json


def native(project):
    """Extend the built-in Dragon level scene without accepting external scripts."""
    base = project["main.gd"]
    source = b'FileAccess.get_file_as_string("res://level.json")'
    if base.count(source) != 1:
        raise ValueError("unsupported Dragon scene loader")
    base = base.replace(source, b'FileAccess.get_file_as_string("res://level-%d.json" % get_tree().get_meta("stage", 0))')
    return {"project.godot": project["project.godot"].replace(b'config/name="Beacon Pier"', b'config/name="Prism Relay"'),
            "main.tscn": project["main.tscn"], "player.gd": project["player.gd"],
            "dragon.gd": base, "main.gd": _NATIVE.encode()}


_NATIVE = '''extends "res://dragon.gd"

var stages: Array = []
var cleared: Array = []
var stage: int = 0
var rank_xp: int = 0
var heading := Label.new()
var navigating := false

func _ready():
    stages = JSON.parse_string(FileAccess.get_file_as_string("res://campaign.json"))["stages"]
    stage = get_tree().get_meta("stage", 0)
    cleared = get_tree().get_meta("cleared", [])
    for i in cleared:
        rank_xp += int(stages[i]["reward"])
    super._ready()
    heading.position = Vector2(16, 45)
    heading.add_theme_font_size_override("font_size", 17)
    heading.add_theme_color_override("font_color", Color("#8effc7"))
    hud.get_parent().add_child(heading)
    _heading()

func _open_stage(i):
    if i < 0 or i >= stages.size():
        return false
    for need in stages[i]["needs"]:
        if not cleared.has(int(need)):
            return false
    return true

func _heading():
    var available := ""
    for i in range(stages.size()):
        if _open_stage(i):
            available += str(i + 1) + ("✓ " if cleared.has(i) else " ")
    var line := "Choose " + available
    if won:
        line = ("Relay complete!  " if cleared.size() == stages.size() else "Enter for next stage   ") + line
    heading.text = "%d   %s    ·    %d XP    ·    %s" % [stage + 1, stages[stage]["level"]["title"], rank_xp, line]

func _physics_process(delta):
    var finished = won
    super._physics_process(delta)
    if won and not finished:
        if not cleared.has(stage):
            cleared.append(stage)
            get_tree().set_meta("cleared", cleared)
            rank_xp += int(stages[stage]["reward"])
        _heading()

func _unhandled_input(event):
    if navigating:
        return
    if event is InputEventKey and event.pressed and not event.echo:
        var target = event.keycode - KEY_1
        if event.keycode == KEY_ENTER and won:
            for i in range(stages.size()):
                if _open_stage(i) and not cleared.has(i):
                    target = i
                    break
        if _open_stage(target):
            navigating = true
            get_tree().set_meta("stage", target)
            get_tree().reload_current_scene()
            return
    super._unhandled_input(event)
'''


def browser(data):
    from skeleton.ai.webcrawler.game_playable_builder import (
        compile_camera_system_js, compile_enemy_behaviors_js, compile_gameplay_system_js,
        compile_input_controls_js, compile_physics_system_js,
    )
    # Keep upgrades and advancement local to the campaign. The underlying
    # input, physics, item collection, combat and camera are Dragon's systems.
    gameplay = compile_gameplay_system_js()
    condition = 'scene.genre==="puzzle" &&\n      state.pickups.some(item=>item.active)'
    if gameplay.count(condition) != 1:
        raise ValueError("unsupported Dragon exit condition")
    script = "\n".join((
        "'use strict';", compile_input_controls_js(), compile_physics_system_js(),
        compile_enemy_behaviors_js(), gameplay.replace(condition, "!portalReady()"),
        compile_camera_system_js(), _PLAY, _PAINT, _PLANNER, _DRAW,
    ))
    if "</script" in script.lower():
        raise ValueError("invalid installed player")
    digest = b64encode(sha256(script.encode()).digest()).decode("ascii")
    raw = json.dumps(data, separators=(",", ":"), ensure_ascii=True, sort_keys=True).replace("<", r"\u003c")
    return (_HTML.replace("@HASH@", digest).replace("@SCRIPT@", script)
            .replace("@DATA@", raw).encode())


_HTML = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none';style-src 'unsafe-inline';script-src 'sha256-@HASH@';base-uri 'none';form-action 'none'">
<title>Prism Relay · Dragon Arcade</title>
<style>
*{box-sizing:border-box}
:root{--accent:#76f2ca;--paper:#eef4ff;--dim:#a5b5ca;--muted:#344056;color-scheme:dark;font:15px/1.4 system-ui}
body{margin:0;background:#0a0e19;color:var(--paper)}
main{margin:auto;max-width:1310px;padding:clamp(10px,2vw,28px)}
h1,h2,p{margin:0}h1{font-size:clamp(25px,4vw,40px);letter-spacing:-.045em;line-height:1.1}
h2{font-size:19px;letter-spacing:-.02em}
header,nav,.line,.row{display:flex;align-items:center;gap:7px;flex-wrap:wrap}
header,.line{justify-content:space-between}
header{padding-bottom:13px;border-bottom:1px solid var(--muted);margin-bottom:14px}
small,output{color:var(--accent);font:bold 12px/1.5 monospace;letter-spacing:.08em}
section{display:grid;grid-template-columns:minmax(0,1fr) 255px;gap:18px;align-items:start}
article,aside{display:grid;gap:12px;min-width:0}
aside{background:#121b2b;padding:15px;border-radius:14px}
button,select{background:#1b273a;border:1px solid var(--muted);border-radius:8px;color:var(--paper);padding:8px 12px;
 font:600 14px system-ui;cursor:pointer;min-width:0;touch-action:manipulation}
button:disabled{opacity:.5;cursor:default}
button:hover:enabled,button[aria-pressed=true]{border-color:var(--accent);color:var(--accent)}
button:focus-visible,select:focus-visible,canvas:focus-visible{outline:3px solid #ffc675;outline-offset:2px}
button.primary{background:var(--accent);color:#0b1423;border-color:transparent}
button.primary:hover:enabled{background:#f3fffe;color:#0b1423}
#stageList,#skills{display:grid;gap:5px}
#stageList button,#skills button{text-align:left;padding:8px;font-size:13px}
#stageList button[aria-pressed=true]{background:#183947}
#stageList span{float:right}
#skills{grid-template-columns:repeat(3,1fr)}
#skills button{text-align:center;padding:7px 2px;font-size:12px}
#status,#advice{color:#fdd286}
p,label{font-size:13px;color:var(--dim)}
canvas{display:block;width:100%;border-radius:12px;background:#101829;touch-action:none;image-rendering:pixelated}
#editor{display:grid;gap:10px}
#paint{cursor:crosshair;border:1px solid #394962}
#pad button{font-size:16px;padding:10px 14px;touch-action:none;user-select:none}
#pad button:active{background:#41536a}
#score{font-weight:700;color:#ffc674;font-size:14px}
#status{min-height:20px}
#meter{height:6px;width:100%;border:0;accent-color:var(--accent)}
#meter::-webkit-progress-bar{background:#283853;border-radius:3px}
#meter::-webkit-progress-value{background:var(--accent);border-radius:3px}
[hidden]{display:none!important}
@media(max-width:860px){section{grid-template-columns:minmax(0,1fr)}#stageList{grid-template-columns:repeat(auto-fit,minmax(155px,1fr))}
header{align-items:end}aside{gap:9px}#game{max-height:75vh;object-fit:contain}button,select{font-size:13px;padding:7px 8px}}
@media(max-width:480px){header{gap:10px}article{gap:9px}#pad button{padding:10px 12px}#score{font-size:12px}h2{font-size:17px}}
#planner{color:var(--paper);background:#0c1423;border:1px solid #41516d;border-radius:16px;
 padding:clamp(12px,2.2vw,26px);width:min(980px,95vw);max-height:94vh}
#planner::backdrop{background:#030612cf}
#planner section{grid-template-columns:minmax(0,1fr) minmax(0,1fr);margin-top:14px}
#planner select{max-width:100%}
#planner #suggest,#planStatus{color:#ffcd86}
#planStatus:empty{display:none}
#chart{max-height:210px;object-fit:contain}
#exposure{width:100%;height:7px;accent-color:#ff8f77}
#planRows>div{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;
 gap:6px;padding:6px 0;border-bottom:1px solid var(--muted);font-size:12px}
#planRows select{font-size:13px;font-weight:500;padding:6px}
#planRows span{color:var(--accent)}
#planRows>div:first-child{border-top:1px solid var(--muted)}
@media(max-width:740px){#planner section{grid-template-columns:minmax(0,1fr)}}
</style></head>
<body><main>
<header><div><small>DRAGON &nbsp; / &nbsp; ARCADE</small><h1>Prism Relay</h1></div>
<nav><button id="plan">Plan route</button><button id="save">Save progress</button><button id="load">Load progress</button>
<button id="edit">Edit stage</button><button class="primary" id="share">Export HTML</button>
<input id="saveFile" type="file" accept=".json" hidden></nav></header>
<section><article>
<div class="line"><h2 id="current"></h2><span id="score"></span></div>
<output id="goal"></output>
<div id="player">
<canvas id="game" width="960" height="448" aria-label="Dragon game. Click to focus, then use the arrow keys." tabindex="0"></canvas>
</div>
<div id="editor" hidden>
<div class="row"><label>Stage <select id="editStage"></select></label><label>Brush <select id="brush">
<option value="#">Wall</option><option value=".">Floor</option><option value="C">Token</option>
<option value="E">Foe</option><option value="^">Spikes</option><option value="P">Start</option><option value="G">Portal</option>
</select></label><button id="undo">Undo</button><button id="redo">Redo</button>
<button id="restore">Original</button><button id="mirror">Mirror</button></div>
<canvas id="paint" tabindex="0" aria-label="Editable map. Arrow keys select a cell, Space paints it."></canvas>
<p id="advice" role="status"></p>
<p>Drag to paint. Use arrows and Space for precise edits. The trail checks connected tiles.
Test jumps and combat in play. Select any stage to edit it. Applying map changes starts a fresh campaign.</p>
<div class="row"><button id="apply" class="primary">Apply and play</button><button id="cancel">Cancel</button>
<button id="exportMap">Save map</button><button id="importMap">Load map</button>
<input id="mapFile" type="file" accept=".json" hidden></div></div>
<div id="pad" class="row" aria-label="Controls">
<button data-button="left" aria-label="Left">←</button><button data-button="right" aria-label="Right">→</button>
<button data-button="up" aria-label="Up">↑</button><button data-button="down" aria-label="Down">↓</button>
<button data-button="jump">Jump</button><button data-button="dash">Dash</button>
<button data-button="attack">Hit</button><button id="pause">Pause</button><button id="retry">Retry</button>
<button class="primary" id="next" hidden>Next stage</button></div>
<p id="status" role="status"></p><p id="help"></p>
</article><aside>
<div class="line"><h2>Stages</h2><output id="cleared"></output></div>
<progress id="meter" max="1" value="0"></progress>
<div id="stageList"></div>
<div class="line"><h2>Upgrades</h2><output id="points"></output></div>
<small id="level"></small><div id="skills"></div>
<p id="kit"></p><p>Add lives, raise speed or slow enemies. Changes take effect when you start a stage.</p>
<button id="clearSave">New campaign</button>
</aside></section>
<dialog id="planner" aria-labelledby="plannerTitle">
<div class="line"><h2 id="plannerTitle">Plan route</h2><button id="planClose">Close</button></div>
<section>
<article>
<output id="orders" aria-live="polite"></output>
<p>Choose the order of your first clears. Each row shows total XP, rank and available points if you save your upgrades.</p>
<div class="row"><select id="sortMode" aria-label="Prioritize available stages">
<option value="xp">Most XP first</option><option value="length">Fewest steps first</option>
<option value="danger">Fewest exposed tiles first</option><option value="number">Stage number first</option>
</select><button id="sortRoute">Reorder</button></div>
<div id="planRows"></div>
<p>Follow route sets the order for Next stage until you reset or load a campaign. You still have to earn each clear.</p>
<div class="row"><button id="follow" class="primary">Follow route</button><button id="savePlan">Save plan</button>
<button id="loadPlan">Load plan</button><input id="planFile" type="file" accept=".json,application/json" hidden></div>
<p>Load a plan to review and edit its order. Keep the campaign HTML and save progress separately for your maps and upgrades.</p>
<p id="planStatus" role="status"></p>
</article><aside>
<h2>Map review</h2>
<select id="analysisStage" aria-label="Review stage"></select>
<p id="depends"></p>
<canvas id="chart" role="img" aria-label="Stage map with a trail between the start and portal"></canvas>
<p>Mint trail · Blue start · Lime portal · Gold tokens · Red threats</p>
<output id="layout"></output><p id="objectives"></p>
<progress id="exposure" aria-label="Exposed trail tiles" value="0" max="1"></progress>
<p id="risk"></p><p id="suggest"></p>
<p>Grid trails skip walls and spikes. Jumps, combat and detours need a playtest.</p>
<button id="reviewEdit">Edit this map</button>
</aside></section></dialog>
</main>
<script type="application/json" id="relay">@DATA@</script>
<script>@SCRIPT@</script></body></html>"""


_PLAY = r'''
const $ = id=>document.getElementById(id);
const campaign=JSON.parse($("relay").textContent),stages=campaign.stages;
const canvas=$("game"),ctx=canvas.getContext("2d"),camera={x:0,y:0};
const nodes=[...document.querySelectorAll("[data-button]")];
let hudToken="",resetPending=false;
const state={},types={P:"player",C:"collectible",E:"enemy","^":"hazard",G:"goal"};
const kit=campaign.settings.kit,palette=campaign.colors;
const original=stages.map(s=>s.level.grid);
const grids=campaign.custom||original.slice();
const blank=()=>({done:[],skills:{health:0,movement:0,combat:0}});
let scene,active=0,progress=blank(),editing=false,clock=0,previous=0,accumulator=0;
const stage=()=>stages[active];
const unlocked=(i,p=progress)=>stages[i].needs.every(n=>p.done.includes(n));
let following=[];
const nextStage=()=>following.find(i=>unlocked(i)&&!progress.done.includes(i))??
  stages.findIndex((s,i)=>unlocked(i)&&!progress.done.includes(i));
const notice=message=>$("status").textContent=message;
const pointCount=n=>n+(n===1?" pt":" pts");
function playerStats(p){
  let xp=p.done.reduce((sum,i)=>sum+stages[i].reward,0),level=1;
  while(xp>=100*level*level)level++;
  const points=level-1-Object.values(p.skills).reduce((sum,n)=>sum+n,0);
  return {xp,level,points};
}
function validateSave(data){
  const exact=(obj,fields)=>obj&&typeof obj==="object"&&!Array.isArray(obj)&&
    Object.keys(obj).sort().join("|")===fields.join("|")&&fields.every(k=>Object.hasOwn(obj,k));
  if(!exact(data,["campaign","done","grids","schema","skills"])||
      data.schema!=="skeleton.arcade.progress.v1"||data.campaign!==campaign.campaign||
      JSON.stringify(data.grids)!==JSON.stringify(grids)||
      !Array.isArray(data.done)||data.done.length>stages.length||
      !exact(data.skills,["combat","health","movement"]))return null;
  const p=blank();
  for(const i of data.done){
    if(!Number.isSafeInteger(i)||i<0||i>=stages.length||p.done.includes(i)||!unlocked(i,p))return null;
    p.done.push(i);
  }
  for(const key of Object.keys(p.skills)){
    const value=data.skills[key];
    if(!Number.isSafeInteger(value)||value<0||value>5)return null;
    p.skills[key]=value;
  }
  return playerStats(p).points>=0?p:null;
}
function download(name,content,type="application/json"){
  const tag=document.createElement("a");tag.download=name;
  tag.href=URL.createObjectURL(new Blob([content],{type}));tag.click();
  setTimeout(()=>URL.revokeObjectURL(tag.href),30000);
}
$("save").onclick=()=>{
  download("prism-progress.json",JSON.stringify({schema:"skeleton.arcade.progress.v1",
    campaign:campaign.campaign,grids,...progress}));
  notice("Saved cleared stages and upgrades. Keep this campaign HTML for your stage layouts.");
};
$("load").onclick=()=>$("saveFile").click();
$("saveFile").onchange=async event=>{
  const file=event.target.files[0];event.target.value="";
  if(!file)return;
  try{
    if(!file.size||file.size>65536)throw Error();
    const p=validateSave(JSON.parse(await file.text()));
    if($("planner").open){
      $("planStatus").textContent="Progress load cancelled. Close the planner and load progress again.";
      return;
    }
    if(!p||editing)throw Error();
    following=[];progress=p;
    launch(Math.max(0,nextStage()));
    notice("Progress restored. Continue with an unlocked stage.");
  }catch{notice("Use a progress file from this campaign with these exact maps.")}
};
function forgetReset(){
  resetPending=false;$("clearSave").textContent="New campaign";
}
$("clearSave").onclick=()=>{
  if(progress.done.length&&!resetPending){
    resetPending=true;
    $("clearSave").textContent="Confirm reset";
    notice("Press Confirm reset to clear progress and upgrades. Maps stay intact.");
    return;
  }
  forgetReset();following=[];progress=blank();launch(0);
};
$("clearSave").onblur=forgetReset;
// Keep a pristine shell before any data is rendered. Only vetted grid strings
// are inserted as inert JSON, and the installed script hash is unchanged.
const shell="<!doctype html>"+document.documentElement.outerHTML;
$("share").onclick=()=>{
  const begin=shell.indexOf($("relay").textContent);
  if(begin<0||editing)return;
  const safe=JSON.stringify({...campaign,custom:grids}).replaceAll("<","\\u003c");
  download("prism-relay.html",shell.slice(0,begin)+safe+shell.slice(begin+$("relay").textContent.length),
           "text/html;charset=utf-8");
  notice("Exported all maps and tools. Use Save progress separately to keep your upgrades.");
};
function panel(){
  const {xp,level,points}=playerStats(progress);
  $("cleared").textContent=progress.done.length+" / "+stages.length;
  $("meter").value=progress.done.length/stages.length;
  $("level").textContent="Rank "+level+" · "+xp+" XP";
  $("points").textContent=pointCount(points);
  const planned=following.length?nextStage():-1;
  $("stageList").replaceChildren();
  stages.forEach((s,i)=>{
    const button=document.createElement("button"),extra=document.createElement("span");
    const done=progress.done.includes(i),open=unlocked(i);
    extra.textContent=done?"✓":i===planned?"Next":open?"+"+s.reward:"Locked";
    button.append(extra,s.code+"  "+s.level.title);
    button.title=open?s.level.genre:"Clear "+s.needs.map(id=>stages[id].level.title).join(" and ");
    button.disabled=!open||editing;
    button.setAttribute("aria-pressed",String(i===active));
    button.onclick=()=>launch(i);$("stageList").append(button);
  });
  $("skills").replaceChildren();
  for(const [key,label] of Object.entries({health:"Lives",movement:"Speed",combat:"Slow"})){
    const b=document.createElement("button"),rank=progress.skills[key];
    b.textContent=label+" "+rank+"/5";
    b.disabled=editing||rank>=5||points<1;
    b.onclick=()=>{
      if(playerStats(progress).points>0&&progress.skills[key]<5){
        progress.skills[key]++;panel();
        notice("Upgrade equipped. Retry or choose another stage to activate it.");
      }
    };
    $("skills").append(b);
  }
  $("kit").textContent={scout:"Scout · Faster travel and a side-view dash.",
    guardian:"Guardian · Two extra lives per stage.",
    jumper:"Jumper · Double jump in side view and slower foes when exploring."}[kit];
}
function goals(){
  const action=scene.genre==="action";
  return [action?Math.min(4,state.pickups.length):0,action?Math.min(2,state.enemies.length):0];
}
function portalReady(){
  const [tokens,foes]=goals();
  return state.pickups.filter(p=>!p.active).length>=tokens&&state.enemies.filter(p=>!p.active).length>=foes;
}
function launch(i,practice=false){
  if(editing||(!unlocked(i)&&!practice))return;
  active=i;hudToken="";
  const s=stage(),grid=grids[i],physics={...s.physics};
  physics.max_lives+=progress.skills.health;
  physics.move_speed+=progress.skills.movement*.45;
  physics.enemy_speed*=1-progress.skills.combat*.09;
  scene={width:grid[0].length,height:grid.length,genre:s.level.genre,
    mechanics:s.mechanics,physics,entities:[],collision:grid.map(row=>[...row].map(c=>+(c==="#")))};
  grid.forEach((r,y)=>[...r].forEach((c,x)=>{
    if(types[c])scene.entities.push({type:types[c],x:x*TILE,y:y*TILE,width:TILE,height:TILE});
  }));
  const top=scene.genre==="exploration";
  for(const b of nodes){
    const k=b.dataset.button;
    b.hidden=k==="jump"?top:k==="dash"?!scene.mechanics.includes("dash"):k==="up"||k==="down"?!top:false;
  }
  $("current").textContent=s.code+" / "+s.level.title;
  $("help").textContent=(top?"Use WASD or the arrows in all four directions.":
    "Use A/D or arrows. Space jumps."+(kit==="scout"?" Shift dashes.":""))+
    " J strikes. P pauses. R retries. Stages unlock on a clear.";
  notice(!unlocked(i)?"Practice only. Clear the earlier stages to earn XP here.":
    "Reach the portal. Defeat foes with J or the Hit button.");
  keys.clear();for(const name in touch)touch[name]=false;
  restart();camera.x=camera.y=0;updateCamera(2);accumulator=0;
  panel();hud();draw();canvas.focus({preventScroll:true});
}
function hud(){
  const token=[state.paused,state.player.alive,state.won,state.lives,state.score].join(",");
  if(token===hudToken)return;
  hudToken=token;
  $("pause").textContent=state.paused?"Resume":"Pause";
  $("pause").disabled=!state.player.alive||state.won;
  $("score").textContent=state.lives+" lives  ·  "+pointCount(state.score);
  const [tokens,foes]=goals();
  const todo=[];
  if(tokens)todo.push("Tokens "+Math.min(tokens,state.pickups.filter(x=>!x.active).length)+"/"+tokens);
  if(foes)todo.push("Foes "+Math.min(foes,state.enemies.filter(x=>!x.active).length)+"/"+foes);
  $("goal").textContent=[scene.genre.toUpperCase(),...todo,portalReady()?"Portal open":"Portal locked"].join("  ·  ");
  $("next").hidden=!state.won||nextStage()<0;
}
function finish(){
  if(!unlocked(active)){notice("Practice complete. Return to an unlocked stage.");return}
  if(!progress.done.includes(active)){
    progress.done.push(active);
    notice("Stage cleared! +"+stage().reward+" XP. "+(nextStage()<0?"Relay complete!":"Choose another stage."));
  }else notice("Replay complete. Each stage awards XP once.");
  panel();
}
$("pause").onclick=()=>{state.paused=!state.paused;hud();canvas.focus({preventScroll:true})};
$("retry").onclick=()=>launch(active,true);
$("next").onclick=()=>{const i=nextStage();if(i>=0)launch(i)};
// Dragon keyboard controls listen on window. Leave editor shortcuts,
// button activation and OS commands to their actual target.
document.addEventListener("keydown",e=>{
  if(editing||$("planner").open||e.metaKey||e.altKey||e.ctrlKey||
     (e.code==="Space"&&e.target.tagName==="BUTTON")){
    e.stopPropagation();return;
  }
  if(e.code==="KeyR"){
    e.stopPropagation();
    if(!e.repeat)launch(active,true);
  }
});
function frame(now){
  const dt=previous?Math.min(.1,(now-previous)/1000):0;previous=now;
  if(!editing&&!$("planner").open){
    const wasWon=state.won,alive=state.player.alive;
    if(!state.paused&&alive&&!wasWon){
      accumulator=Math.min(.15,accumulator+dt);
      while(accumulator>=1/60&&!state.won&&state.player.alive){
        physicsStep(1/60);updateEnemies(1/60);updateGameState();
        accumulator-=1/60;clock+=1/60;
      }
      if(state.won)finish();
      else if(!state.player.alive)notice("Out of lives. Retry to play this stage again.");
    }
    updateCamera(Math.max(dt,1/60));hud();draw();
  }
  requestAnimationFrame(frame);
}
'''


_PAINT = r'''
const paint=$("paint"),pen=paint.getContext("2d"),tile=24;
let history=[],cursor=0,draft=[],origin=null,stroke=null,cell=0,selection=0,pages=[];
const editSpec=()=>stages[selection].level;
const editWidth=()=>editSpec().grid[0].length;
const editHeight=()=>editSpec().grid.length;
stages.forEach((s,i)=>$("editStage").add(new Option(s.code+" / "+s.level.title,i)));
function where(grid,symbol){return grid.join("").indexOf(symbol)}
function inspect(grid,index=selection){
  const text=grid.join(""),w=grid[0].length,h=grid.length;
  const count=c=>text.split(c).length-1;
  if(count("P")!==1||count("G")!==1)return {error:"A start and a portal are required."};
  if(count("C")>40||count("E")>12||count("^")>128)
    return {error:"Use up to 40 tokens, 12 foes and 128 spikes."};
  const start=where(grid,"P"),goal=where(grid,"G");
  const previous=new Map([[start,-1]]),queue=[start];
  for(let j=0;j<queue.length;j++){
    const pos=queue[j];
    for(const dest of [pos-w,pos-1,pos+1,pos+w]){
      if(dest<0||dest>=w*h||Math.abs(pos%w-dest%w)>1||previous.has(dest)||"#^".includes(text[dest]))continue;
      queue.push(dest);previous.set(dest,pos);
    }
  }
  if(!previous.has(goal))return {error:"Leave a route to the portal free of walls and spikes."};
  const required=stages[index].level.genre==="action"?"CE":"C";
  for(let i=0;i<text.length;i++){
    if(required.includes(text[i])&&!previous.has(i))return {error:"Connect the objective at "+(1+i%w)+", "+(1+Math.floor(i/w))+"."};
  }
  const trail=[];
  for(let i=goal;i!==-1;i=previous.get(i))trail.push(i);
  return {trail,summary:count("C")+" tokens · "+count("E")+" foes · "+(trail.length-1)+" steps on the grid."};
}
function redraw(){
  $("apply").textContent=progress.done.length?"Apply and reset progress":"Apply and play";
  const info=inspect(draft),w=editWidth();
  const colors={"#":palette[2],".":"#121e34","P":"#66dcff","G":"#8fffb1","C":"#ffc960","E":"#ef777c","^":"#d96175"};
  [...draft.join("")].forEach((c,i)=>{
    const x=i%w*tile,y=Math.floor(i/w)*tile;
    pen.fillStyle=colors[c];pen.fillRect(x,y,tile-1,tile-1);
    if(c!=="#"&&c!=="."){
      pen.fillStyle="#152031";pen.font="bold 17px monospace";
      pen.fillText(c,x+6,y+17);
    }
  });
  if(info.trail){
    pen.beginPath();
    for(const i of info.trail)pen.lineTo((i%w+.5)*tile,(Math.floor(i/w)+.5)*tile);
    pen.strokeStyle="#78f0bd96";pen.lineWidth=3;pen.stroke();
  }
  pen.lineWidth=3;pen.strokeStyle="#fff";
  pen.strokeRect(cell%w*tile+1,Math.floor(cell/w)*tile+1,tile-3,tile-3);
  $("advice").textContent=info.error||info.summary;
  $("undo").disabled=cursor===0;$("redo").disabled=cursor===history.length-1;
  $("apply").disabled=$("exportMap").disabled=!!info.error;
}
function commit(rows){
  if(rows.join("")!==history[cursor].join("")){
    history.splice(cursor+1);history.push(rows);
    if(history.length>100)history.shift();
    cursor=history.length-1;
  }
  draft=history[cursor];redraw();
}
function colorAt(i){
  const brush=$("brush").value,chars=[...draft.join("")];
  if(chars[i]===brush||chars[i]==="G"||chars[i]==="P")return;
  if(brush==="G"||brush==="P")chars[chars.indexOf(brush)]=".";
  chars[i]=brush;
  draft=draft.map((row,y)=>chars.slice(y*row.length,(y+1)*row.length).join(""));
}
function pointer(e){
  const bounds=paint.getBoundingClientRect();
  const x=Math.floor((e.clientX-bounds.left)*editWidth()/bounds.width);
  const y=Math.floor((e.clientY-bounds.top)*editHeight()/bounds.height);
  if(x<0||y<0||x>=editWidth()||y>=editHeight())return;
  cell=y*editWidth()+x;colorAt(cell);redraw();
}
paint.onpointerdown=e=>{
  if(stroke!==null||e.button!==0)return;
  stroke=e.pointerId;paint.focus({preventScroll:true});paint.setPointerCapture(stroke);pointer(e);
};
paint.onpointermove=e=>{if(stroke===e.pointerId)pointer(e)};
paint.onlostpointercapture=e=>{if(stroke===e.pointerId){stroke=null;commit(draft)}};
paint.onkeydown=e=>{
  const w=editWidth(),at=cell;
  if(e.key==="ArrowRight"&&cell%w!==w-1)cell++;
  if(e.key==="ArrowLeft"&&cell%w!==0)cell--;
  if(e.key==="ArrowDown"&&cell+w<w*editHeight())cell+=w;
  if(e.key==="ArrowUp"&&cell>=w)cell-=w;
  if(e.code==="Space"||e.key==="Enter"){e.preventDefault();colorAt(cell);commit(draft)}
  if(e.key.startsWith("Arrow"))e.preventDefault();
  if(cell!==at)redraw();
};
$("undo").onclick=()=>{if(cursor>0){draft=history[--cursor];redraw()}};
$("redo").onclick=()=>{if(cursor+1<history.length){draft=history[++cursor];redraw()}};
$("restore").onclick=()=>commit(original[selection]);
$("mirror").onclick=()=>commit(draft.map(row=>[...row].reverse().join("")));
$("exportMap").onclick=()=>{
  if(inspect(draft).error)return;
  download("stage-"+stages[selection].code+".json",JSON.stringify({...editSpec(),grid:draft},null,2));
};
$("importMap").onclick=()=>$("mapFile").click();
$("mapFile").onchange=async event=>{
  const file=event.target.files[0],request=origin,snapshot=draft;
  event.target.value="";if(!file)return;
  try{
    if(!file.size||file.size>65536)throw Error();
    const doc=JSON.parse(await file.text());
    if(request!==origin||snapshot!==draft||!editing)return;
    const base=editSpec(),grid=doc.grid;
    if(!doc||typeof doc!=="object"||Array.isArray(doc)||
       Object.keys(doc).sort().join("|")!==Object.keys(base).sort().join("|")||
       !["schema","title","genre","source_blueprint"].every(k=>doc[k]===base[k])||
       !Array.isArray(grid)||grid.length!==editHeight()||
       !grid.every(row=>typeof row==="string"&&row.length===editWidth()&&!/[^#.PCGE^]/.test(row))||
       inspect(grid).error)throw Error();
    commit(grid);notice("Imported "+base.title+". Choose Apply and play to use this layout.");
  }catch{notice("Check that your map belongs to this stage and has a clear route.")}
};
function mode(edit){
  editing=edit;
  $("editor").hidden=!edit;$("player").hidden=$("pad").hidden=edit;
  for(const id of ["save","load","share","clearSave","edit","plan"])$(id).disabled=edit;
  keys.clear();for(const k in touch)touch[k]=false;
  panel();
}
function selectMap(i){
  selection=i;origin={};stroke=null;
  paint.width=editWidth()*tile;paint.height=editHeight()*tile;
  history=pages[i].history;cursor=pages[i].cursor;draft=history[cursor];
  cell=where(draft,"P");
  $("editStage").value=String(i);
  $("current").textContent=stages[i].code+" / "+editSpec().title;
  $("goal").textContent="EDITOR · "+editSpec().genre.toUpperCase();
  $("score").textContent="";
  notice("Move the start or portal by painting its new position on an empty tile.");
  redraw();paint.focus({preventScroll:true});
}
function startEditor(i){
  mode(true);pages=grids.map(grid=>({history:[grid],cursor:0}));selectMap(i);
}
$("edit").onclick=()=>startEditor(active);
$("editStage").onchange=e=>{
  if(inspect(draft).error){
    $("editStage").value=String(selection);notice("Repair the current map before switching.");
    return;
  }
  pages[selection].cursor=cursor;selectMap(Number(e.target.value));
};
$("cancel").onclick=()=>{
  mode(false);notice("Stage edits discarded.");hudToken="";
  $("current").textContent=stage().code+" / "+stage().level.title;
  canvas.focus({preventScroll:true});
};
$("apply").onclick=()=>{
  if(inspect(draft).error)return;
  pages[selection].cursor=cursor;
  const edits=pages.map(p=>p.history[p.cursor]);
  if(JSON.stringify(edits)!==JSON.stringify(grids)){
    grids.splice(0,grids.length,...edits);following=[];progress=blank();
  }
  mode(false);launch(selection,true);
};
'''


_PLANNER = r'''
// The reviewed state table accounts for first clears only. Geometry always
// comes from the current maps so saved edits cannot inherit stale counts.
const planner=$("planner"),states=campaign.planner.states;
let route=[],readings=[],planRevision=0;
const maskOf=indices=>indices.reduce((m,i)=>m|(1<<i),0);
function reading(grid,i){
  const cells=grid.join(""),w=grid[0].length,count=c=>cells.split(c).length-1;
  const tokens=count("C"),foes=count("E"),spikes=count("^"),action=stages[i].level.genre==="action";
  const info=inspect(grid,i),trail=info.trail||[],danger=[];
  for(let pos=0;pos<cells.length;pos++)if("E^".includes(cells[pos]))danger.push(pos);
  const exposed=trail.filter(index=>danger.some(pos=>Math.abs(pos%w-index%w)+
    Math.abs(Math.floor(pos/w)-Math.floor(index/w))<=2)).length;
  const tips=[];
  if(info.error)tips.push(info.error);
  if(action&&tokens<4)tips.push("The token requirement has dropped. Add tokens to require four pickups.");
  if(action&&foes<2)tips.push("Add foes to require two defeats before the portal opens.");
  if(trail.length&&exposed/trail.length>.35)tips.push("Move foes or spikes away from the trail for a gentler approach.");
  if(trail.length&&trail.length<10)tips.push("Move the portal farther from the start for a longer stage.");
  if(!tips.length)tips.push(stages[i].level.genre==="exploration"?
    "Check camera movement and tight corners while collecting tokens.":"Play through the jumps and test the landing areas.");
  return {stage:stages[i].code,edited:grid.some((line,y)=>line!==original[i][y]),tokens,foes,spikes,
    needTokens:action?Math.min(4,tokens):0,needFoes:action?Math.min(2,foes):0,
    steps:trail.length?trail.length-1:null,exposed,trailTiles:trail.length,tips};
}
function drawAnalysis(i){
  const grid=grids[i],h=grid.length,w=grid[0].length,chart=$("chart"),pen=chart.getContext("2d");
  const step=12,info=readings[i];
  chart.width=w*step;chart.height=h*step;
  const routeCells=new Set(inspect(grid,i).trail||[]);
  const ink={"#":"#384b63","C":"#ffd16a","E":"#ff687e","^":"#ff687e","P":"#6edbff","G":"#c7ff8a"};
  [...grid.join("")].forEach((c,index)=>{
    pen.fillStyle=ink[c]||(routeCells.has(index)?"#3eb891":"#101929");
    pen.fillRect(index%w*step,Math.floor(index/w)*step,step-1,step-1);
  });
  $("analysisStage").value=String(i);
  $("layout").textContent=stages[i].level.genre+" · "+(info.edited?"Edited":"Original")+
    " · "+w+" × "+h+" · "+(info.steps===null?"No trail":info.steps+" grid steps");
  $("objectives").textContent=info.tokens+" tokens · "+info.foes+" foes · "+info.spikes+" spikes. "+
    (info.needTokens||info.needFoes?"Portal needs "+info.needTokens+" pickups and "+info.needFoes+" defeats.":"Portal starts open.");
  $("exposure").max=Math.max(1,info.trailTiles);$("exposure").value=info.exposed;
  $("risk").textContent=info.exposed+" of "+info.trailTiles+" trail tiles within two grid steps of a foe or spike.";
  $("suggest").textContent=info.tips.join(" ");
  const deps=stages[i].needs.map(n=>stages[n].code);
  $("depends").textContent=deps.length?"Requires "+deps.join(" and "):"Available from the start";
}
function fillRoute(prefix,priority){
  const proposed=prefix.slice();
  let mask=maskOf(progress.done.concat(proposed));
  while(states[mask].choices.length){
    const choices=states[mask].choices;
    const next=priority.find(i=>choices.includes(i))??choices[0];
    proposed.push(next);mask|=1<<next;
  }
  return proposed;
}
function renderRoute(focus=-1){
  planRevision++;
  $("planStatus").textContent="";
  const rows=$("planRows"),cleared=maskOf(progress.done);
  rows.replaceChildren();
  const choices=states[cleared].orders;
  $("orders").textContent=route.length?choices.toLocaleString()+" remaining stage order"+(choices===1?"":"s"):
    "All stages cleared";
  $("follow").disabled=!route.length;$("sortRoute").disabled=!route.length;
  let mask=cleared;
  const spent=Object.values(progress.skills).reduce((a,b)=>a+b,0);
  route.forEach((index,j)=>{
    const line=document.createElement("div"),select=document.createElement("select"),label=document.createElement("span");
    for(const id of states[mask].choices)select.add(new Option(stages[id].code+" · "+stages[id].level.title,id));
    select.setAttribute("aria-label","Stage choice "+(j+1));select.value=String(index);
    select.onchange=()=>{
      const id=Number(select.value);
      route=fillRoute([...route.slice(0,j),id],route);
      drawAnalysis(id);renderRoute(j);
    };
    mask|=1<<index;
    const result=states[mask];
    label.textContent=result.xp+" XP · Rank "+result.rank+" · "+pointCount(result.points-spent);
    line.append(select,label);rows.append(line);
    if(j===focus)select.focus();
  });
}
stages.forEach((s,i)=>$("analysisStage").add(new Option(s.code+" · "+s.level.title,i)));
$("analysisStage").onchange=e=>drawAnalysis(Number(e.target.value));
$("sortRoute").onclick=()=>{
  const value=$("sortMode").value;
  const cost=i=>value==="xp"?-stages[i].reward:value==="length"?readings[i].steps??Infinity:
    value==="danger"?readings[i].exposed:i;
  route=fillRoute([],stages.map((s,i)=>i).sort((a,b)=>cost(a)-cost(b)));
  renderRoute();drawAnalysis(route[0]??active);
};
$("plan").onclick=()=>{
  if(editing)return;
  keys.clear();for(const k in touch)touch[k]=false;
  readings=grids.map(reading);
  route=fillRoute([],following);renderRoute();drawAnalysis(active);planner.showModal();
};
$("planClose").onclick=()=>planner.close();
$("follow").onclick=()=>{
  following=route.slice();planner.close();
  notice("Next stage follows your plan. You can still select any unlocked stage.");
  panel();
};
$("reviewEdit").onclick=()=>{
  const i=Number($("analysisStage").value);
  planner.close();startEditor(i);
};
function planDocument(p,order){
  return {schema:"skeleton.arcade.plan.v1",campaign:campaign.campaign,grids,
    cleared:p.done.map(i=>stages[i].code),order:order.map(i=>stages[i].code),
    skills:p.skills,remainingOrders:states[maskOf(p.done)].orders,stages:readings,
    scope:"Planned first clears. Grid trails ignore jumping, enemies and detours."};
}
$("savePlan").onclick=()=>{
  planRevision++;
  download("prism-plan.json",JSON.stringify(planDocument(progress,route),null,2));
  $("planStatus").textContent="Plan saved. Save progress separately to keep clears and upgrades.";
};
// Traverse only the shape of a locally generated record. Key order is irrelevant.
function samePlanData(expected,received){
  if(expected===null||typeof expected!=="object")return expected===received;
  if(!received||typeof received!=="object"||Array.isArray(expected)!==Array.isArray(received))return false;
  const fields=Object.keys(expected);
  return fields.length===Object.keys(received).length&&fields.every(k=>
    Object.hasOwn(received,k)&&samePlanData(expected[k],received[k]));
}
function readPlan(data){
  if(data?.schema!=="skeleton.arcade.plan.v1")
    return {error:"Choose a JSON file from Save plan. Use Load progress for a progress file."};
  if(data.campaign!==campaign.campaign)return {error:"This plan belongs to a different campaign. Open its original game."};
  if(!samePlanData(grids,data.grids))
    return {error:"The maps differ. Open the exported HTML with the matching maps, then load this plan."};
  const invalid={error:"Invalid plan. Check the stage order and map report, or save a new plan."};
  if(!Array.isArray(data.cleared)||!Array.isArray(data.order)||
     data.cleared.length+data.order.length!==stages.length)return invalid;
  const index=code=>stages.findIndex(s=>s.code===code);
  // Validate the historical checkpoint, but never import its clears or skills.
  const saved=validateSave({schema:"skeleton.arcade.progress.v1",campaign:campaign.campaign,
    grids,done:data.cleared.map(index),skills:data.skills});
  if(!saved)return invalid;
  const order=data.order.map(index);
  let mask=maskOf(saved.done);
  for(const i of order){
    if(!states[mask].choices.includes(i))return invalid;
    mask|=1<<i;
  }
  if(!samePlanData(planDocument(saved,order),data))return invalid;
  if(saved.done.some(i=>!progress.done.includes(i)))
    return {error:"This plan needs earlier clears. Load the matching progress file or earn those clears first."};
  const pending=order.filter(i=>!progress.done.includes(i));
  const notes=[];
  if(pending.length!==order.length)notes.push("Already cleared stages were skipped.");
  if(!samePlanData(progress.skills,saved.skills))notes.push("Your current upgrades were kept.");
  notes.push(pending.length?"Plan loaded for review. Choose Follow route to use it.":"All stages already cleared.");
  return {pending,message:notes.join(" ")};
}
$("loadPlan").onclick=()=>$("planFile").click();
$("planFile").onchange=async event=>{
  const file=event.target.files[0];event.target.value="";
  if(!file)return;
  const revision=++planRevision;
  const current=()=>revision===planRevision&&planner.open&&!editing;
  const status=$("planStatus");
  if(!file.size||file.size>65536){status.textContent="Choose a nonempty plan JSON up to 64 KiB.";return}
  status.textContent="Checking plan…";
  try{
    const raw=await file.text();
    if(!current())return;
    const result=readPlan(JSON.parse(raw));
    if(result.error){status.textContent=result.error;return}
    route=result.pending;
    renderRoute();drawAnalysis(route[0]??active);
    status.textContent=result.message;
  }catch{
    if(current())status.textContent="Cannot read this file. Choose a JSON file from Save plan.";
  }
};
'''


_DRAW = r'''
function sprite(x,y,rows,scale,colors,flip=false){
  rows.forEach((line,i)=>{
    for(let j=0;j<line.length;j++)if(line[j]!=="."){
      ctx.fillStyle=colors[Number(line[j])];
      ctx.fillRect(x+(flip?line.length-j-1:j)*scale,y+i*scale,scale,scale);
    }
  });
}
const runner=["....111...","..11111111",".11111111.","111111111.","113333333.","113330030.","113333333.","22221111..","..222221..",".11222111.","1112222111","...3333...","..33..33..",".111..111."];
const sentry=["1........1","111....111",".11111111.","..222222..",".22222222.","2220000222","2203003022","1220000221",".12222221.","..11..11.."];
const reduce=matchMedia("(prefers-reduced-motion: reduce)").matches;
function backdrop(w,h){
  const bg=ctx.createLinearGradient(0,0,0,h);
  bg.addColorStop(0,"#090f1e");bg.addColorStop(.85,palette[1]);bg.addColorStop(1,palette[2]);
  ctx.fillStyle=bg;ctx.fillRect(0,0,w,h);
  const seed=stage().seed;
  for(let i=0;i<106;i++){
    ctx.fillStyle=i%5?"#ffffff64":palette[7];
    ctx.fillRect((i*127+seed*17)%w,(i*i*43+seed*7)%h,i%4?2:3,2);
  }
  const x=w*.76-camera.x*.12,y=h*.31-camera.y*.08;
  ctx.fillStyle=palette[5];ctx.beginPath();ctx.arc(x,y,59,0,Math.PI*2);ctx.fill();
  ctx.save();ctx.clip();ctx.fillStyle="#0f172c55";
  for(let i=0;i<6;i++)ctx.fillRect(x-66,y+1+i*9,132,2+i);
  ctx.restore();
  for(let layer=1;layer<=2;layer++){
    const speed=.05*layer,shift=camera.x*speed;
    for(let i=-1;i<28;i++){
      const pos=i*50-shift%50,k=i+Math.floor(shift/50)+1;
      const top=h*.75-Math.sin(k*4.5+seed+layer)*50+layer*27;
      ctx.fillStyle=layer===1?"#15213bbf":"#0d182c";ctx.fillRect(pos,top,51,h-top);
      ctx.fillRect(pos+12,top-14,18,14);
      ctx.fillStyle=palette[layer+1];
      for(let n=0;n<3;n++)ctx.fillRect(pos+9+n*10,top+11,4,7);
    }
  }
}
function draw(){
  const w=canvas.width,h=canvas.height,t=reduce?0:clock;
  backdrop(w,h);
  ctx.save();ctx.translate(-Math.round(camera.x),-Math.round(camera.y));
  for(let j=0;j<scene.height;j++)for(let i=0;i<scene.width;i++){
    const x=i*TILE,y=j*TILE;
    if(x<camera.x-TILE||x>camera.x+w||y<camera.y-TILE||y>camera.y+h)continue;
    if(!scene.collision[j][i]){
      if(scene.genre==="exploration"){
        ctx.fillStyle=(i+j)%2?"#182940":"#18263b";ctx.fillRect(x,y,32,32);
      }
      continue;
    }
    ctx.fillStyle="#0b1426";ctx.fillRect(x,y,32,32);
    const top=j>0&&!scene.collision[j-1][i];
    ctx.fillStyle=top?palette[2]:palette[1];ctx.fillRect(x,y,31,29);
    ctx.fillStyle=top?palette[6]:palette[2];ctx.fillRect(x,y,31,top?4:2);
    ctx.fillStyle="#05162f70";ctx.fillRect(x+7,y+10,18,10);
  }
  for(const a of state.hazards){
    ctx.fillStyle="#ff6e79";
    for(let i=0;i<2;i++){
      const x=a.x+16*i,y=a.y+32;
      ctx.beginPath();ctx.moveTo(x,y);ctx.lineTo(x+8,y-27);ctx.lineTo(x+16,y);ctx.fill();
    }
  }
  const g=state.goal;
  ctx.fillStyle=portalReady()?"#76ffb7":"#ff9357";
  ctx.fillRect(g.x+3,g.y,26,32);
  ctx.fillStyle="#101928";ctx.fillRect(g.x+8,g.y+5,16,27);
  ctx.fillStyle=portalReady()?"#acebdc":"#fed38f";
  ctx.fillRect(g.x+12,g.y+10+Math.round(4*Math.sin(4*t)),8,8);
  for(const p of state.pickups)if(p.active){
    const x=p.x+10,y=p.y+10+Math.round(2*Math.sin(4*t+p.x));
    ctx.fillStyle="#733403";ctx.fillRect(x-7,y-8,15,18);
    ctx.fillStyle="#ffc960";ctx.fillRect(x-7,y-8,14,14);
    ctx.fillStyle="#fff7c5";ctx.fillRect(x-5,y-7,5,10);
    ctx.fillStyle="#da8d42";ctx.fillRect(x+2,y-4,3,8);
  }
  for(const e of state.enemies)if(e.active){
    sprite(Math.round(e.x)+2,Math.round(e.y)+4,sentry,2,["#2e1334","#f27684","#d84767","#ffe9af"]);
  }
  const p=state.player;
  if(p.alive){
    ctx.globalAlpha=p.invincible>0?.78:1;
    sprite(Math.round(p.x),Math.round(p.y),runner,2,["#112842","#93f9f6","#fd9a60","#225685"],p.vx<0);
    ctx.globalAlpha=1;
    if(state.attackCooldown>.17){
      ctx.strokeStyle="#fff3c1";ctx.lineWidth=4;ctx.beginPath();
      ctx.arc(p.x+11,p.y+14,30,p.vx<0?2.35:-.79,p.vx<0?3.93:.79);ctx.stroke();
    }
  }
  ctx.restore();
  if(state.paused||state.won||!p.alive){
    ctx.fillStyle="#080e1cd9";ctx.fillRect(0,h*.36,w,h*.28);
    ctx.textAlign="center";ctx.fillStyle="#fff";ctx.font="bold 39px system-ui";
    ctx.fillText(state.won?"Stage clear":!p.alive?"Out of lives":"Paused",w/2,h*.49);
    ctx.font="21px system-ui";ctx.fillStyle=palette[7];
    ctx.fillText(state.won?(nextStage()>=0?"Choose the next stage":"All stages cleared"):
      !p.alive?"R to retry":"P to resume",w/2,h*.57);
    ctx.textAlign="left";
  }
}
launch(0);requestAnimationFrame(frame);
'''
