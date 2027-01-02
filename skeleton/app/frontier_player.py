"""Fixed, offline player templates. Both render the same verified campaign.json."""

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none';style-src 'unsafe-inline';script-src 'sha256-@HASH@';base-uri 'none';form-action 'none'">
<title>@TITLE@ · Frontier</title><style>
*{box-sizing:border-box}body{margin:0;background:#0a1822;color:#f1faff;font:16px/1.5 system-ui,sans-serif}
main{width:min(920px,100%);padding:clamp(12px,3vw,26px);margin:auto}
.line,.bar,#options{display:flex;align-items:center;gap:9px;flex-wrap:wrap}
.line{justify-content:space-between}small{color:#99ecdd;letter-spacing:.11em;font-weight:bold}
h1{margin:10px 0;font:clamp(24px,4vw,38px)/1.05 Georgia,serif}
#readout{color:#ffdf90;font-weight:bold;font-variant-numeric:tabular-nums}
p{margin:6px 0 10px;color:#b8cfdb}strong{color:#f0f7ff}
#chart{position:relative;max-width:100%;margin:auto}
canvas{display:block;width:100%;border-radius:12px}
#guide{position:absolute;pointer-events:none;display:grid;place-items:center}
#guide svg{width:74%;height:74%;filter:drop-shadow(0 2px 1px #061832)}
button{appearance:none;font:inherit;color:#e5f6ff;cursor:pointer;padding:9px 14px;min-width:45px;min-height:44px;
border-radius:9px;background:#1d354b;border:1px solid #486073;touch-action:manipulation}
button:hover:enabled,button[aria-pressed=true]{background:#24575a;border-color:#9eefe1}
button:disabled{opacity:.45;cursor:default}button:focus-visible{outline:3px solid #f3cf77;outline-offset:2px}
#options button{background:#92ead3;color:#10243a;border-color:transparent;font-weight:650}
#options button:hover{background:#b9ffea}#options{margin-bottom:.8rem}#message{color:#ffe49a}
.bar{gap:5px}.bar.dir button{font-size:1.25rem}footer{border-top:1px solid #284356;padding-top:9px;margin-top:16px;font-size:.86rem;color:#aac6d2}
@media(max-width:600px){.line{justify-content:center}.bar{width:100%;justify-content:center}button{padding:8px 10px;font-size:.9rem}}
</style></head><body><main>
<header class="line"><small id="chapter"></small><span id="readout"></span></header>
<h1>@TITLE@</h1><p><strong id="mission"></strong></p>
<div id="chart"><canvas id="map" aria-label="Island chart. Collect the beacon and reach the exit."></canvas><div id="guide">@GUIDE@</div></div>
<p id="message" role="status"></p><div id="options"></div>
<div class="line">
<div class="bar dir"><button data-dir="left" aria-label="Left">←</button><button data-dir="up" aria-label="Up">↑</button><button data-dir="down" aria-label="Down">↓</button><button data-dir="right" aria-label="Right">→</button></div>
<div class="bar"><button id="trail">Trail</button><button id="undo">Undo</button><button id="retry">Retry</button><button id="new">New run</button></div>
</div><footer>Arrow keys or WASD to move. Gold beacon first, then the green gate. Pink diamonds add 50 points. Red storms cost two extra fuel. H shows a safe route from the start. U undoes a move. R retries the chapter. N restarts the campaign.</footer>
</main><script>@SCRIPT@</script></body></html>"""

SCRIPT = r"""
'use strict';
const game=@DATA@;
const $=id=>document.getElementById(id);
const canvas=$('map'),ctx=canvas.getContext('2d');
const w=game.width,h=game.height,colors=game.colors,cell=64;
canvas.width=w*cell;canvas.height=h*cell;
$('chart').style.maxWidth=(w*54)+'px';
const offsets={left:-1,right:1,up:-w,down:w};
let stage,level,bank,state,undo,trail;
function begin(number,score){
 stage=number;level=game.chapters[stage];bank=score;
 state={pos:level.route[0],fuel:level.fuel,points:bank,light:false,loot:[],end:''};
 undo=[];trail=false;render();
}
function move(direction){
 if(state.end)return;
 const dest=state.pos+offsets[direction];
 if(dest<0||dest>=w*h||Math.abs(dest%w-state.pos%w)>1||level.tiles[dest]===2){
  $('message').textContent='Deep water. Choose a land tile.';return
 }
 undo.push(state);
 const storm=level.storms.includes(dest);
 state={...state,pos:dest,fuel:Math.max(0,state.fuel-(storm?3:1))};
 let message=storm?'Storm crossing. Three fuel used.':'';
 if(!state.light&&dest===level.signal){state.light=true;state.points+=100}
 if(level.coins.includes(dest)&&!state.loot.includes(dest)){
  state.loot=[...state.loot,dest];state.points+=50;message='Collected a diamond. +50 points.'
 }
 if(dest===level.route.at(-1)&&state.light){
  state.points+=200+state.fuel;
  state.end=level.exits.length?'next':'won';
 }else if(state.fuel===0)state.end='lost';
 render(message)
}
function choose(i){
 if(state.end==='next'&&i>=0&&i<level.exits.length)begin(level.exits[i],state.points)
}
function tile(i){
 const pixel=(x,y,a,b,color)=>{ctx.fillStyle=color;ctx.fillRect(x,y,a,b)};
 const sea=level.tiles[i]===2;
 ctx.save();ctx.translate((i%w)*cell,Math.floor(i/w)*cell);
 if(sea){
  const dx=(i*13)%15;
  pixel(10+dx,24,19,3,colors[1]);pixel(29+dx,20,14,3,colors[1]);pixel(17+dx,41,12,3,colors[1]);
 }else{
  pixel(1,2,62,61,colors[1]);pixel(1,1,62,56,colors[2]);
  pixel(1,1,62,3,colors[3]);pixel(6+i%15,13+(i*7)%33,6,4,colors[1]);
  pixel(43,12+(i*11)%28,7,3,colors[1]);
  if(trail&&level.route.includes(i))pixel(26,26,12,12,'#fff9c9');
  if(level.storms.includes(i)){
   for(const x of [10,27,44]){
    pixel(x,24,12,18,'#a33241');pixel(x+3,17,6,18,'#ff7b79')
   }
  }
  if(level.coins.includes(i)&&!state.loot.includes(i)){
   ctx.save();ctx.translate(32,32);ctx.rotate(Math.PI/4);
   pixel(-11,-11,22,22,'#802f64');pixel(-9,-9,18,18,'#ffb4e1');pixel(-7,-7,8,8,'white');ctx.restore()
  }
  if(i===level.signal&&!state.light){
   pixel(16,42,32,8,'#71421c');pixel(29,14,6,30,'#ffeab0');
   pixel(18,12,28,21,'#e8a126');pixel(23,15,18,14,'#ffec78');pixel(28,18,8,8,'white')
  }
  if(i===level.route.at(-1)){
   pixel(11,12,42,42,'#123834');pixel(15,9,34,38,state.light?'#98ffcc':'#6fa89b');
   pixel(22,17,20,35,colors[0]);if(!state.light)pixel(14,30,36,5,'#98ffcc')
  }
 }
 ctx.restore()
}
function render(note=''){
 ctx.fillStyle=colors[0];ctx.fillRect(0,0,canvas.width,canvas.height);
 for(let i=0;i<w*h;i++)tile(i);
 Object.assign($('guide').style,{left:(state.pos%w)*100/w+'%',top:Math.floor(state.pos/w)*100/h+'%',width:100/w+'%',height:100/h+'%'});
 $('chapter').textContent='FRONTIER   /   CHART '+(stage+1);
 $('mission').textContent=level.objective;
 $('readout').textContent=state.fuel+' fuel   ·   '+state.loot.length+'/3 gems   ·   '+state.points+' pts';
 $('trail').setAttribute('aria-pressed',String(trail));$('undo').disabled=!undo.length;
 for(const b of document.querySelectorAll('[data-dir]'))b.disabled=Boolean(state.end);
 $('message').textContent=({lost:'Out of fuel. Undo or retry this crossing.',won:'Campaign complete! '+state.points+' points.',
 next:'Crossing complete. Choose the next chart.'})[state.end]||note||(state.light?'Beacon lit. Reach the green gate.':'Reach the gold beacon to open the gate.');
 $('options').replaceChildren();
 if(state.end==='next')level.exits.forEach((index,i)=>{
  const b=document.createElement('button');b.textContent=(i+1)+' · '+game.chapters[index].objective;
  b.onclick=()=>choose(i);$('options').append(b)
 })
}
$('trail').onclick=()=>{trail=!trail;render()};
$('undo').onclick=()=>{if(undo.length){state=undo.pop();render()}};
$('retry').onclick=()=>begin(stage,bank);$('new').onclick=()=>begin(game.start,0);
for(const b of document.querySelectorAll('[data-dir]'))b.onclick=()=>move(b.dataset.dir);
canvas.onclick=e=>{
 const rect=canvas.getBoundingClientRect(),x=Math.floor((e.clientX-rect.left)*w/rect.width),y=Math.floor((e.clientY-rect.top)*h/rect.height);
 for(const [key,value] of Object.entries(offsets))if(y*w+x===state.pos+value)move(key)
};
document.addEventListener('keydown',e=>{
 if(e.altKey||e.ctrlKey||e.metaKey)return;
 const key=e.key.toLowerCase(),dir={arrowleft:'left',arrowright:'right',arrowup:'up',arrowdown:'down',a:'left',d:'right',w:'up',s:'down'}[key];
 if(dir){e.preventDefault();move(dir);return}
 if(e.repeat)return;
 if(/^[123]$/.test(key))choose(Number(key)-1);
 const id={u:'undo',h:'trail',r:'retry',n:'new'}[key];
 if(id)$(id).click()
});
begin(game.start,0);
"""

PROJECT = """config_version=5
[application]
config/name="Frontier Survey"
run/main_scene="res://main.tscn"
[display]
window/size/viewport_width=960
window/size/viewport_height=720
window/stretch/mode="canvas_items"
[rendering]
renderer/rendering_method="gl_compatibility"
"""
SCENE = """[gd_scene load_steps=2 format=3]

[ext_resource type="Script" path="res://main.gd" id="1"]

[node name="Frontier" type="Node2D"]
script = ExtResource("1")
"""

GODOT = r'''extends Node2D

var campaign: Dictionary
var level: Dictionary
var stage: int
var bank: int
var state: Dictionary
var steps: Array[Dictionary] = []
var trail := false
var columns: int
var rows: int
var palette: Array[Color] = []
var unit: float
var origin: Vector2

func _ready():
    campaign = JSON.parse_string(FileAccess.get_file_as_string("res://campaign.json"))
    columns = int(campaign.width)
    rows = int(campaign.height)
    unit = min(906.0 / columns, 452.0 / rows)
    origin = Vector2((960 - columns * unit) / 2, 91)
    for color in campaign.colors:
        palette.append(Color(color))
    begin(int(campaign.start), 0)

func begin(number: int, score: int):
    stage = number
    level = campaign.chapters[number]
    bank = score
    state = {"pos": int(level.route[0]), "fuel": int(level.fuel), "points": bank,
        "light": false, "loot": [], "end": ""}
    steps.clear()
    trail = false
    queue_redraw()

func choose(n: int):
    if state.end == "next" and n >= 0 and n < level.exits.size():
        begin(int(level.exits[n]), state.points)

func move(delta: int):
    if state.end != "":
        return
    var dest: int = state.pos + delta
    if dest < 0 or dest >= columns * rows or abs(dest % columns - state.pos % columns) > 1:
        return
    if level.tiles[dest] == 2:
        return
    steps.append(state.duplicate(true))
    state.pos = dest
    state.fuel = maxi(0, state.fuel - (3 if level.storms.has(float(dest)) else 1))
    if dest == level.signal and not state.light:
        state.light = true
        state.points += 100
    if level.coins.has(float(dest)) and not state.loot.has(dest):
        state.loot.append(dest)
        state.points += 50
    if dest == level.route[-1] and state.light:
        state.points += 200 + state.fuel
        state.end = "won" if level.exits.is_empty() else "next"
    elif state.fuel == 0:
        state.end = "lost"
    queue_redraw()

func _input(event):
    if event is InputEventKey and event.pressed:
        match event.keycode:
            KEY_LEFT, KEY_A: move(-1)
            KEY_RIGHT, KEY_D: move(1)
            KEY_UP, KEY_W: move(-columns)
            KEY_DOWN, KEY_S: move(columns)
        if event.echo:
            return
        match event.keycode:
            KEY_U:
                if not steps.is_empty():
                    state = steps.pop_back()
            KEY_H: trail = not trail
            KEY_R: begin(stage, bank)
            KEY_N: begin(campaign.start, 0)
            KEY_1, KEY_2, KEY_3: choose(event.keycode - KEY_1)
        queue_redraw()

func block(at: Vector2, x: int, y: int, width: int, height: int, color: Color):
    draw_rect(Rect2(at + Vector2(x, y) * unit / 32.0, Vector2(width, height) * unit / 32.0), color)

func label(text: String, x: int, y: int, size: int, color: Color):
    draw_string(ThemeDB.fallback_font, Vector2(x, y), text, HORIZONTAL_ALIGNMENT_LEFT, -1, size, color)

func _draw():
    var mint := Color("9cfad8")
    var gold := Color("ffe79c")
    var white := Color("f8faff")
    draw_rect(Rect2(0, 0, 960, 720), Color("0a1822"))
    label(campaign.title, 27, 37, 26, white)
    label("Chart %d    /    %s" % [stage + 1, level.objective], 27, 70, 18, mint)
    label("%d fuel     %d/3 gems     %d pts" % [state.fuel, state.loot.size(), state.points], 594, 37, 19, gold)
    for i in range(rows * columns):
        var at := origin + Vector2(i % columns, floori(float(i) / columns)) * unit
        block(at, 0, 0, 33, 33, palette[0])
        if level.tiles[i] == 2:
            block(at, 4 + i % 6, 14, 9, 2, palette[1])
            block(at, 13 + i % 6, 12, 7, 2, palette[1])
            continue
        block(at, 1, 1, 31, 31, palette[1])
        block(at, 1, 1, 31, 28, palette[2])
        block(at, 1, 1, 31, 2, palette[3])
        if trail and level.route.has(float(i)):
            block(at, 13, 13, 6, 6, gold)
        if level.storms.has(float(i)):
            for x in [4, 13, 22]:
                block(at, x, 11, 6, 11, Color("bb2e44"))
                block(at, x+2, 7, 2, 11, Color("ff9284"))
        if level.coins.has(float(i)) and not state.loot.has(i):
            var diamond := PackedVector2Array()
            for point in [Vector2(16, 6), Vector2(25, 15), Vector2(16, 24), Vector2(7, 15)]:
                diamond.append(at + point * unit / 32.0)
            draw_colored_polygon(diamond, Color("ffb6eb"))
        if i == level.signal and not state.light:
            block(at, 7, 21, 18, 4, Color("794a23"))
            block(at, 14, 8, 4, 14, gold)
            block(at, 8, 5, 16, 11, Color("f0af31"))
            block(at, 11, 7, 10, 7, gold)
        if i == level.route[-1]:
            block(at, 6, 4, 20, 22, mint)
            block(at, 10, 9, 12, 18, palette[0])
            if not state.light:
                block(at, 6, 14, 20, 3, mint)
        if i == state.pos:
            block(at, 13, 2, 6, 9, gold)
            block(at, 4, 8, 24, 16, white)
            block(at, 8, 12, 16, 7, palette[0])
            block(at, 10, 14, 3, 3, mint)
            block(at, 19, 14, 3, 3, mint)
            block(at, 7, 23, 7, 6, gold)
            block(at, 18, 23, 7, 6, gold)
    var hint := "Gate open. Reach the mint arch." if state.light else "Pick up the gold beacon, then reach the mint gate."
    if state.end == "won":
        hint = "Campaign complete! Press N to play again."
    elif state.end == "lost":
        hint = "Out of fuel. Undo or retry."
    elif state.end == "next":
        hint = "Crossing complete. Press a number to continue."
        for i in range(level.exits.size()):
            var chapter: Dictionary = campaign.chapters[int(level.exits[i])]
            label("%d    %s" % [i + 1, chapter.objective], 32, 596 + 22*i, 17, mint)
    label(hint, 28, 570, 19, gold)
    label("Arrows or WASD to move    /    Diamonds +50    /    Red storms cost two extra fuel", 28, 672, 17, white)
    label("H  Trail      U  Undo      R  Retry chart      N  New run", 28, 700, 16, mint)
'''
