"""Portable turn-based dungeon players. Both consume the reviewed game.json."""
from __future__ import annotations

from base64 import b64encode
from hashlib import sha256
import json


def browser(game: dict) -> bytes:
    data = json.dumps(game, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    script = "const game=" + data.replace("<", r"\u003c") + ";\n" + _SCRIPT
    pin = b64encode(sha256(script.encode()).digest()).decode("ascii")
    return _PAGE.replace("@PIN@", pin).replace("@SCRIPT@", script).encode()


_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'sha256-@PIN@'; base-uri 'none'; form-action 'none'">
<title>Delve</title>
<style>
*{box-sizing:border-box}body{margin:0;min-height:100vh;background:radial-gradient(ellipse at top,#20313f,#0a101c 65%);
color:#fff6dc;font:16px system-ui,sans-serif}main{max-width:1200px;margin:auto;padding:18px clamp(10px,3vw,32px)}
header,.stats,.actions{display:flex;align-items:center;gap:8px}header{justify-content:space-between;margin-bottom:14px}
small{display:block;font:700 11px monospace;letter-spacing:.14em;color:#84e3ce;text-transform:uppercase}
h1{margin:3px 0 0;font:700 clamp(24px,3.3vw,38px) Georgia,serif;overflow-wrap:anywhere}
.stats{font-variant-numeric:tabular-nums;justify-content:space-between}
.stats div{border-left:1px solid #3c5364;padding:4px 14px;font-size:21px;font-weight:650}
.stats div:last-child{color:#ffd783}.stats .danger{color:#ff877e}
section{display:grid;grid-template-columns:minmax(0,1fr) 275px;gap:18px;align-items:start}
.board{padding:6px;background:#101b29;border:1px solid #455965;border-radius:12px;box-shadow:0 14px 50px #050b1140}
canvas{width:100%;max-height:74vh;display:block;image-rendering:pixelated;object-fit:contain;touch-action:none}
aside{padding:16px;border-radius:12px;background:#14212f;border:1px solid #344758}
p{font-size:14px;line-height:1.55;color:#c3d5db;margin:12px 0}
#message{color:#ffe19d;font-size:16px;min-height:3em;line-height:1.45;margin:8px 0}
button{cursor:pointer;border:1px solid #425668;border-radius:8px;min-height:42px;background:#233445;
color:#f8f5e8;font:600 14px system-ui;touch-action:manipulation}
button:focus-visible,canvas:focus-visible{outline:3px solid #ffde84}
button:hover{background:#355163}button:active,button[aria-pressed=true]{background:#96ecd2;color:#0d2533}
button:disabled{opacity:.5;cursor:default}.actions{display:grid;grid-template-columns:1fr 1fr;margin-top:14px}
.pad{display:grid;gap:4px;margin:auto;width:min(100%,188px);grid-template-columns:repeat(3,1fr)}
.pad button{font-size:20px}.pad button:first-child{grid-column:2}.pad button:nth-child(2){grid-column:1}
#replay{grid-column:span 2}.legend{display:flex;gap:6px 16px;flex-wrap:wrap;color:#c3d5db;font-size:13px;margin-top:12px}
b{color:#ffb8a6}.gold{color:#ffda7d}.mint{color:#81fbd3}
@media(max-width:820px){
main{padding:10px}header{display:block;margin-bottom:9px}.stats{margin-top:7px}
.stats div{padding:0 7px;font-size:17px}.stats div:first-child{border:0;padding-left:0}
section{display:block}aside{margin-top:10px;padding:11px}.controls{display:grid;grid-template-columns:40% 1fr;gap:9px}
.actions{margin:0;gap:4px}button{font-size:13px;min-height:39px}canvas{max-height:48vh}
#message{font-size:15px;min-height:0;margin:4px 0 10px}.legend{margin-top:8px;font-size:12px}
}
</style></head><body><main>
<header><div><small id="edition">Delve</small><h1 id="title"></h1></div>
<div class="stats"><div><small>Health</small><span id="hp"></span></div>
<div><small>Torch</small><span id="torch"></span></div><div><small>Keys</small><span id="keys"></span></div>
<div><small>Loot</small><span id="loot"></span></div><div><small>Score</small><span id="score"></span></div></div></header>
<section><div><div class="board"><canvas id="map" tabindex="0" aria-label="Dungeon. Move with the arrow keys or WASD."></canvas></div>
<div class="legend"><span class="mint">Hooded scout</span><span class="gold">Gold keys &amp; gates</span>
<span>Pink gems</span><b>Red sentries</b><span class="mint">Mint exit</span></div></div>
<aside><small id="zone"></small><p id="message" role="status"></p>
<div class="controls"><div class="pad" aria-label="Move">
<button data-dir="up" aria-label="North">↑</button><button data-dir="left" aria-label="West">←</button>
<button data-dir="down" aria-label="South">↓</button><button data-dir="right" aria-label="East">→</button></div>
<div class="actions"><button id="hint">Trail · H</button><button id="zoom">Zoom · M</button>
<button id="undo">Undo · U</button><button id="reset">Retry · R</button>
<button id="replay">Replay run · P</button></div></div>
<p>Collect each numbered key to open its gate. Step onto a sentry to fight it once. Each step burns one torch point. Reach the exit with every key and at least one health.</p>
<p>Move with arrows, WASD, swipes or the pad. Trail shows a tested route from the start.</p></aside></section></main>
<script>@SCRIPT@</script></body></html>"""


_SCRIPT = r"""
const $=id=>document.getElementById(id), canvas=$('map'), ctx=canvas.getContext('2d');
const {width:w,height:h}=game, offsets={up:-w,down:w,left:-1,right:1};
const path=new Set(game.route), coins=new Map(game.coins.map(x=>[x.pos,x])), foes=new Map(game.encounters.map(x=>[x.pos,x]));
const zones=['Stone','Lowlands','Terraces','Ridge','Summit'];
let state,steps=[],hint=false,zoom=window.innerWidth<680&&w>22,replay=[],timer=null;
$('title').textContent=game.title;
document.title=game.title+' / Delve';
$('edition').textContent='Delve   /   '+game.settings.terrain+'   /   '+game.settings.difficulty;
function fresh(){
 return {pos:game.start,hp:game.hp,torch:game.torch,keys:[],loot:[],dead:[],score:0,end:'',msg:'Find the gold keys. Watch for sentries.'};
}
function stop(){
 clearInterval(timer);timer=null;replay=[];
}
function retry(){stop();state=fresh();steps=[];hint=false;render()}
function undo(){stop();if(steps.length)state=steps.pop();render()}
function walk(delta){
 const n=state.pos+delta;
 if(state.end||n<0||n>=w*h||Math.abs(n%w-state.pos%w)>1||!game.tiles[n])return;
 const door=game.doors.indexOf(n);
 if(door>=0&&!state.keys.includes(door)){state.msg='Locked. Find key '+(door+1)+'.';render();return}
 steps.push(state);
 state={...state,pos:n,torch:state.torch-1,msg:'Explore the '+zones[game.tiles[n]].toLowerCase()+'.'};
 const key=game.keys.indexOf(n), coin=coins.get(n), foe=foes.get(n);
 if(key>=0&&!state.keys.includes(key)){
  state.keys=[...state.keys,key];state.score+=100;state.msg='Key '+(key+1)+' found. Gate open! +100';
 }
 if(coin&&!state.loot.includes(n)){
  state.loot=[...state.loot,n];state.score+=coin.value;state.msg='Treasure recovered! +'+coin.value;
 }
 if(foe&&!state.dead.includes(n)){
  state.dead=[...state.dead,n];state.hp=Math.max(0,state.hp-foe.damage);
  state.msg=foe.name+' defeated. Lost '+foe.damage+' health.';
 }
 if(state.hp===0){state.end='lost';state.msg='Fallen in battle. Undo or retry.'}
 else if(n===game.goal&&state.keys.length===game.keys.length){
  state.end='won';state.score+=200+state.hp;state.msg='Escaped! +'+(200+state.hp)+' survival bonus.';
 }else if(!state.torch){state.end='lost';state.msg='Torch exhausted. Undo or retry.'}
 else if(n===game.goal)state.msg='The exit needs every key.';
 render();
}
function play(){
 if(timer){stop();render();return}
 if(!steps.length)return;
 replay=[...steps,state].slice(1).map(s=>s.pos);steps=[];state=fresh();
 timer=setInterval(()=>{
  const dest=replay.shift();if(!replay.length)stop();
  walk(dest-state.pos);
 },110);render();
}
function move(delta){stop();walk(delta);render()}
const commands={h:'hint',m:'zoom',u:'undo',r:'reset',p:'replay'};
const keys={arrowup:-w,w:-w,arrowleft:-1,a:-1,arrowdown:w,s:w,arrowright:1,d:1};
document.addEventListener('keydown',e=>{
 if(e.ctrlKey||e.altKey||e.metaKey)return;
 const k=e.key.toLowerCase();
 if(Object.hasOwn(keys,k)){e.preventDefault();move(keys[k])}
 else if(!e.repeat&&Object.hasOwn(commands,k))$(commands[k]).click();
});
$('reset').onclick=retry;$('undo').onclick=undo;$('replay').onclick=play;
$('hint').onclick=()=>{hint=!hint;render()};$('zoom').onclick=()=>{zoom=!zoom;render()};
for(const b of document.querySelectorAll('[data-dir]'))b.onclick=()=>move(offsets[b.dataset.dir]);
let start=null;
canvas.onpointerdown=e=>{start=[e.clientX,e.clientY];canvas.setPointerCapture(e.pointerId)};
canvas.onpointerup=e=>{
 if(!start)return;
 const x=e.clientX-start[0],y=e.clientY-start[1];start=null;
 if(Math.max(Math.abs(x),Math.abs(y))>=14)move(Math.abs(x)>Math.abs(y)?Math.sign(x):Math.sign(y)*w);
};
canvas.onpointercancel=()=>start=null;
function render(){
 for(const k of ['hp','torch','score'])$(k).textContent=state[k];
 $('keys').textContent=state.keys.length+'/'+game.keys.length;
 $('loot').textContent=state.loot.length+'/'+game.coins.length;
 $('hp').classList.toggle('danger',state.hp<=game.hp*.25);
 $('torch').classList.toggle('danger',state.torch<=game.torch*.2);
 $('hint').setAttribute('aria-pressed',hint);$('zoom').setAttribute('aria-pressed',zoom);
 $('undo').disabled=!steps.length;
 $('replay').disabled=!steps.length&&!timer;$('replay').textContent=timer?'Stop replay':'Replay run · P';
 $('zone').textContent=(timer?'Replay':state.end||zones[game.tiles[state.pos]])+'   /   Turn '+steps.length;
 $('message').textContent=state.msg;
 draw();
}
function draw(){
 const cols=zoom?Math.min(w,15):w,rows=zoom?Math.min(h,11):h;
 const x0=Math.min(w-cols,Math.max(0,state.pos%w-7)),y0=Math.min(h-rows,Math.max(0,Math.floor(state.pos/w)-5));
 const size=32;
 if(canvas.width!==cols*size||canvas.height!==rows*size){canvas.width=cols*size;canvas.height=rows*size}
 const box=(x,y,a,b,c)=>{ctx.fillStyle=c;ctx.fillRect(x,y,a,b)};
 const dark='#0a1322', gold='#ffcf59', mint='#7affda', white='#fff6dd';
 ctx.textAlign='center';ctx.font='bold 13px monospace';
 for(let y=0;y<rows;y++)for(let x=0;x<cols;x++){
  const i=(y+y0)*w+x+x0,t=game.tiles[i],k=game.keys.indexOf(i),d=game.doors.indexOf(i);
  ctx.setTransform(1,0,0,1,x*size,y*size);
  box(0,0,32,32,game.colors[0]);
  if(!t){
   box(0,0,31,28,'#ffffff08');
   if(game.tiles[i+w]){box(0,25,32,3,'#ffffff1a');box(0,28,32,4,'#00000048')}
   continue;
  }
  box(0,0,32,32,game.colors[t]);box(0,29,32,3,'#00000020');
  if(i%4===0){box(6,9,3,2,'#ffffff22');box(11,6,6,2,'#ffffff1a')}
  if(hint&&path.has(i)){box(12,12,8,8,dark);box(13,13,6,6,gold)}
  if(i===game.goal){
   box(1,1,30,30,mint);box(5,6,22,25,dark);box(5,22,22,3,mint);box(5,27,22,3,mint);
  }
  if(k>=0&&!state.keys.includes(k)){
   box(2,2,28,28,dark);box(6,5,10,10,gold);box(9,8,4,4,dark);
   box(9,14,4,13,gold);box(12,19,4,3,gold);box(12,24,4,3,gold);
   ctx.fillStyle=white;ctx.fillText(k+1,22,21);
  }
  if(d>=0&&!state.keys.includes(d)){
   box(2,0,28,32,dark);for(let j=4;j<30;j+=7)box(j,2,3,28,gold);
   box(8,7,16,18,dark);ctx.fillStyle=white;ctx.fillText(d+1,16,21);
  }
  if(coins.has(i)&&!state.loot.includes(i)){
   box(11,5,10,20,'#a1307d');box(6,10,20,10,'#f173c3');box(11,6,10,10,'#ffb7f0');box(11,7,5,5,white);
  }
  if(foes.has(i)&&!state.dead.includes(i)){
   box(4,5,24,22,dark);box(5,4,5,7,'#ffabb1');box(22,4,5,7,'#ffabb1');
   box(6,10,20,13,'#df4354');box(8,13,16,6,dark);box(11,14,10,4,white);
   box(15,13,3,6,'#e53e58');box(8,22,4,4,'#ffabb1');box(20,22,4,4,'#ffabb1');
  }
  if(i===state.pos){
   box(3,6,26,24,dark);box(7,2,18,6,mint);box(5,7,22,15,mint);box(8,10,16,9,dark);
   box(11,12,3,5,white);box(18,12,3,5,white);box(7,21,18,4,gold);box(8,25,6,5,mint);box(19,25,6,5,mint);
  }
 }
}
retry();
"""


PROJECT = """config_version=5
[application]
config/name="Delve"
run/main_scene="res://main.tscn"
[display]
window/size/viewport_width=1080
window/size/viewport_height=800
window/stretch/mode="canvas_items"
[rendering]
renderer/rendering_method="gl_compatibility"
"""

SCENE = """[gd_scene load_steps=2 format=3]

[ext_resource type="Script" path="res://main.gd" id="1"]

[node name="Delve" type="Node2D"]
script = ExtResource("1")
"""

GODOT = r'''extends Node2D

const MINT := Color("7affda")
const GOLD := Color("ffcf59")
const WHITE := Color("fff6dd")
const DARK := Color("0a1322")
const ZONES := ["Stone", "Lowlands", "Terraces", "Ridge", "Summit"]
var game: Dictionary
var state: Dictionary
var steps: Array[Dictionary] = []
var replay: Array[int] = []
var elapsed := 0.0
var hint := false
var zoom := false
var w: int
var h: int
var coins := {}
var foes := {}
var route := {}
var colors: Array[Color] = []
var unit: int
var at: Vector2

func _ready() -> void:
    game = JSON.parse_string(FileAccess.get_file_as_string("res://game.json"))
    w = int(game.width)
    h = int(game.height)
    for c in game.colors:
        colors.append(Color(c))
    for item in game.coins:
        coins[int(item.pos)] = item
    for enemy in game.encounters:
        foes[int(enemy.pos)] = enemy
    for i in game.route:
        route[int(i)] = true
    reset()

func reset() -> void:
    state = {"pos":int(game.start), "hp":int(game.hp), "torch":int(game.torch),
        "keys":[], "loot":[], "dead":[], "score":0, "end":"",
        "msg":"Find the gold keys. Watch for sentries."}
    steps.clear()
    replay.clear()
    hint = false
    queue_redraw()

func play() -> void:
    if replay.is_empty() and not steps.is_empty():
        var tape: Array[int] = []
        for i in range(1, steps.size()):
            tape.append(steps[i].pos)
        tape.append(state.pos)
        reset()
        replay = tape
        elapsed = 0
    else:
        replay.clear()
    queue_redraw()

func _process(delta: float) -> void:
    if not replay.is_empty():
        elapsed += delta
        if elapsed >= 0.11:
            elapsed -= 0.11
            move(int(replay.pop_front()) - state.pos)

func move(delta: int) -> void:
    if state.end != "" or (absi(delta) != 1 and absi(delta) != w):
        return
    var n: int = state.pos + delta
    if n < 0 or n >= w*h or absi(n % w - state.pos % w) > 1 or game.tiles[n] == 0:
        return
    var door: int = game.doors.find(float(n))
    if door >= 0 and not state["keys"].has(door):
        state.msg = "Locked. Find key %d." % (door + 1)
        queue_redraw()
        return
    steps.append(state.duplicate(true))
    state.pos = n
    state.torch -= 1
    state.msg = "Explore the " + ZONES[int(game.tiles[n])].to_lower() + "."
    var key: int = game["keys"].find(float(n))
    if key >= 0 and not state["keys"].has(key):
        state["keys"].append(key)
        state.score += 100
        state.msg = "Key %d found. Gate open! +100" % (key + 1)
    if coins.has(n) and not state.loot.has(n):
        state.loot.append(n)
        state.score += int(coins[n].value)
        state.msg = "Treasure recovered! +%d" % coins[n].value
    if foes.has(n) and not state.dead.has(n):
        state.dead.append(n)
        state.hp = maxi(0, state.hp - int(foes[n].damage))
        state.msg = "%s defeated. Lost %d health." % [foes[n].name, foes[n].damage]
    if state.hp == 0:
        state.end = "lost"
        state.msg = "Fallen in battle. Undo or retry."
    elif n == game.goal and state["keys"].size() == game["keys"].size():
        state.end = "won"
        state.score += 200 + state.hp
        state.msg = "Escaped! +%d survival bonus." % (200 + state.hp)
    elif state.torch == 0:
        state.end = "lost"
        state.msg = "Torch exhausted. Undo or retry."
    elif n == game.goal:
        state.msg = "The exit needs every key."
    queue_redraw()

func _input(event: InputEvent) -> void:
    if not event.is_pressed():
        return
    var key := 0
    if event is InputEventKey:
        key = event.keycode
    elif event is InputEventJoypadButton:
        key = {JOY_BUTTON_DPAD_LEFT:KEY_LEFT, JOY_BUTTON_DPAD_RIGHT:KEY_RIGHT,
            JOY_BUTTON_DPAD_UP:KEY_UP, JOY_BUTTON_DPAD_DOWN:KEY_DOWN, JOY_BUTTON_Y:KEY_H,
            JOY_BUTTON_B:KEY_U, JOY_BUTTON_X:KEY_R, JOY_BUTTON_A:KEY_M, JOY_BUTTON_START:KEY_P}.get(event.button_index, 0)
    var directions := {KEY_LEFT:-1, KEY_A:-1, KEY_RIGHT:1, KEY_D:1, KEY_UP:-w, KEY_W:-w, KEY_DOWN:w, KEY_S:w}
    if directions.has(key):
        replay.clear()
        move(directions[key])
    elif not event.is_echo():
        match key:
            KEY_H: hint = not hint
            KEY_M: zoom = not zoom
            KEY_R: reset()
            KEY_P: play()
            KEY_U:
                replay.clear()
                if not steps.is_empty():
                    state = steps.pop_back()
    queue_redraw()

func box(x: int, y: int, width: int, height: int, color: Color) -> void:
    var p := (Vector2(x,y) * unit / 32.0).round()
    var q := (Vector2(x+width,y+height) * unit / 32.0).round()
    draw_rect(Rect2(at+p, q-p), color)

func text(value: String, x: float, y: float, size: int, color: Color) -> void:
    draw_string(ThemeDB.fallback_font, Vector2(x,y), value, HORIZONTAL_ALIGNMENT_LEFT, -1, size, color)

func tile(i: int) -> void:
    var terrain: int = int(game.tiles[i])
    box(0,0,32,32,colors[terrain])
    if terrain == 0:
        if i+w < w*h and game.tiles[i+w] != 0:
            box(0,25,32,3,Color("ffffff1a"))
            box(0,28,32,4,Color("00000048"))
        return
    box(0,29,32,3,Color("00000020"))
    if i%4 == 0:
        box(6,9,3,2,Color("ffffff22"))
        box(11,6,6,2,Color("ffffff1a"))
    if hint and route.has(i):
        box(12,12,8,8,DARK)
        box(13,13,6,6,GOLD)
    if i == game.goal:
        box(1,1,30,30,MINT)
        box(5,6,22,25,DARK)
        box(5,22,22,3,MINT)
        box(5,27,22,3,MINT)
    var key: int = game["keys"].find(float(i))
    var door: int = game.doors.find(float(i))
    var font_size := maxi(11, roundi(unit*0.42))
    if key >= 0 and not state["keys"].has(key):
        box(2,2,28,28,DARK)
        box(6,5,10,10,GOLD)
        box(9,8,4,4,DARK)
        box(9,14,4,13,GOLD)
        box(12,19,4,3,GOLD)
        box(12,24,4,3,GOLD)
        text(str(key+1), at.x+unit*0.52, at.y+unit*0.69, font_size, WHITE)
    if door >= 0 and not state["keys"].has(door):
        box(2,0,28,32,DARK)
        for j in [4,11,18,25]:
            box(j,2,3,28,GOLD)
        box(8,7,16,18,DARK)
        text(str(door+1), at.x+unit*0.32, at.y+unit*0.69, font_size, WHITE)
    if coins.has(i) and not state.loot.has(i):
        box(11,5,10,20,Color("a1307d"))
        box(6,10,20,10,Color("f173c3"))
        box(11,6,10,10,Color("ffb7f0"))
        box(11,7,5,5,WHITE)
    if foes.has(i) and not state.dead.has(i):
        box(4,5,24,22,DARK)
        box(5,4,5,7,Color("ffabb1"))
        box(22,4,5,7,Color("ffabb1"))
        box(6,10,20,13,Color("df4354"))
        box(8,13,16,6,DARK)
        box(11,14,10,4,WHITE)
        box(15,13,3,6,Color("e53e58"))
    if i == state.pos:
        box(3,6,26,24,DARK)
        box(7,2,18,6,MINT)
        box(5,7,22,15,MINT)
        box(8,10,16,9,DARK)
        box(11,12,3,5,WHITE)
        box(18,12,3,5,WHITE)
        box(7,21,18,4,GOLD)
        box(8,25,6,5,MINT)
        box(19,25,6,5,MINT)

func _draw() -> void:
    draw_rect(Rect2(0,0,1080,800),DARK)
    var cols := mini(w,15) if zoom else w
    var rows := mini(h,11) if zoom else h
    var x0 := clampi(state.pos % w-7, 0, w-cols)
    var y0 := clampi(floori(float(state.pos)/w)-5, 0, h-rows)
    unit = floori(minf(827.0/cols,616.0/rows))
    var origin := Vector2(18+(827-cols*unit)/2.0,74+(616-rows*unit)/2.0).round()
    for y in range(rows):
        for x in range(cols):
            at = origin+Vector2(x,y)*unit
            tile((y+y0)*w+x+x0)
    text("DELVE   /   "+game.title,24,43,26,WHITE)
    text("Health %d    Torch %d    Keys %d/%d    Loot %d/%d    Score %d" % [
        state.hp, state.torch, state["keys"].size(), game["keys"].size(), state.loot.size(),
        game.coins.size(), state.score],435,42,18,GOLD)
    var zone: String = ZONES[int(game.tiles[state.pos])] if state.end=="" else state.end.to_upper()
    if not replay.is_empty():
        zone = "REPLAY"
    text(zone+"   /   "+str(steps.size()),859,119,20,MINT)
    text(game.settings.terrain.capitalize(),859,150,18,WHITE)
    text("Gold keys open",859,222,18,GOLD)
    text("numbered gates.",859,247,18,GOLD)
    text("Pink gems give loot.",859,296,18,Color("ffb7f0"))
    text("Red sentries strike",859,345,18,Color("ffabb1"))
    text("once on entry.",859,370,18,Color("ffabb1"))
    text("Reach the mint exit",859,419,18,MINT)
    text("with every key.",859,444,18,MINT)
    text("One step burns",859,512,18,WHITE)
    text("one torch point.",859,537,18,WHITE)
    text("Trail shows a route",859,603,17,WHITE)
    text("from the start.",859,628,17,WHITE)
    text(state.msg,24,725,21,GOLD)
    text("WASD, arrows or D-pad     Trail H/Y     Zoom M/A     Undo U/B     Retry R/X     Replay P/Start",24,772,18,MINT)
'''
