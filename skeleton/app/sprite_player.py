"""Lantern Trail players for verified sprite exports. No engine or browser launches."""
from __future__ import annotations

from base64 import b64encode
from hashlib import sha256
import json

# Clockwise from east so that screen-space atan2 maps directly to a walk cycle.
_DIRECTIONS = ("east", "south_east", "south", "south_west",
               "west", "north_west", "north", "north_east")
_LIGHTS = ((90, 90), (310, 175), (522, 110), (465, 261), (220, 275), (102, 204))


def native(scale: int) -> dict[str, bytes]:
    script = _GODOT.replace("@SCALE@", str(scale)).replace("@DIRECTIONS@", json.dumps(_DIRECTIONS))
    script = script.replace("@LIGHTS@", ", ".join(f"Vector2({x}, {y})" for x, y in _LIGHTS))
    return {"project.godot": _PROJECT.encode(), "trail.tscn": _SCENE.encode(),
            "trail.gd": script.encode()}


_PROJECT = """config_version=5

[application]
config/name="Lantern Trail"
run/main_scene="res://trail.tscn"

[display]
window/size/viewport_width=640
window/size/viewport_height=360
window/size/window_width_override=960
window/size/window_height_override=540
window/stretch/mode="canvas_items"

[rendering]
renderer/rendering_method="gl_compatibility"
textures/canvas_textures/default_texture_filter=0
"""


_SCENE = """[gd_scene load_steps=2 format=3]

[ext_resource type="Script" path="res://trail.gd" id="1"]

[node name="Trail" type="Node2D"]
script = ExtResource("1")
"""


_GODOT = """extends Node2D

const DIRECTIONS = @DIRECTIONS@
const LIGHTS = [@LIGHTS@]
const SKINS = [preload("res://sprites/runner.tres"), preload("res://sprites/alternate.tres")]
var actor := AnimatedSprite2D.new()
var lights := LIGHTS.duplicate()
var skin := 0
var elapsed := 0.0

func _ready() -> void:
    actor.sprite_frames = SKINS[skin]
    actor.texture_filter = CanvasItem.TEXTURE_FILTER_NEAREST
    actor.scale = Vector2.ONE * (3.0 / @SCALE@)
    add_child(actor)
    reset()

func reset() -> void:
    actor.position = Vector2(320, 90)
    lights = LIGHTS.duplicate()
    actor.play("idle")
    elapsed = 0.0
    queue_redraw()

func _unhandled_key_input(event: InputEvent) -> void:
    if not event.is_pressed() or event.is_echo():
        return
    if event.keycode == KEY_R:
        reset()
    if event.keycode == KEY_C:
        skin = 1 - skin
        actor.sprite_frames = SKINS[skin]
        actor.play("idle")

func _physics_process(delta: float) -> void:
    if lights.is_empty():
        return
    elapsed += delta
    var axis := Input.get_vector("ui_left", "ui_right", "ui_up", "ui_down")
    if axis.length_squared() > 0.0:
        actor.play(DIRECTIONS[posmod(roundi(axis.angle() * 4.0 / PI), 8)])
        actor.position = (actor.position + axis * delta * 150).clamp(Vector2(24, 64), Vector2(616, 304))
    else:
        actor.play("idle")
    for point in lights.duplicate():
        if actor.position.distance_to(point) <= 24:
            lights.erase(point)
    if lights.is_empty():
        actor.play("idle")
    queue_redraw()

func _draw() -> void:
    draw_rect(Rect2(0, 0, 640, 360), Color("122332"))
    draw_rect(Rect2(0, 40, 640, 288), Color("1b4144"))
    for i in range(80):
        draw_rect(Rect2(i * 107 % 640, 45 + i * 89 % 270, 4, 2), Color("356255"))
    for point in lights:
        draw_circle(point, 15, Color("ecbd4533"))
        draw_circle(point, 9, Color("ecbd45"))
        draw_circle(point, 5, Color("fff7c2"))
    var font := ThemeDB.fallback_font
    var title := "Lantern Trail" if not lights.is_empty() else "Trail complete!"
    draw_string(font, Vector2(16,26), title, HORIZONTAL_ALIGNMENT_LEFT, -1, 18)
    draw_string(font, Vector2(447,26), "%d / 6 lights   %.1f s" % [6-lights.size(), elapsed])
    draw_string(font, Vector2(16,349), "Arrows to move      C to change palette      R to restart")
"""


def browser(fields, alternate, files) -> bytes:
    meta = json.loads(files["sprites/runner.json"])
    hitboxes = json.loads(files["sprites/runner.hitboxes.json"])
    data = {
        "title": fields["actor"].title() + " · " + fields["gear"].title(),
        "scale": meta["pixel_scale"],
        "directions": _DIRECTIONS, "lights": _LIGHTS,
        "animations": {a["name"]: a["frame_ids"] for a in meta["animations"]},
        "frames": {f["frame_id"]: [f["rect_px"], f["duration_ms"], b["exact_source_rects"]]
                   for f, b in zip(meta["frames"], hitboxes["frames"], strict=True)},
        "cues": meta["frame_cues"]["by_animation_frame"],
        "skins": {
            name: b64encode(files[f"sprites/{asset}.png"]).decode()
            for name, asset in ((fields["palette"], "runner"), (alternate, "alternate"))
        },
    }
    script = "const data=" + json.dumps(data, separators=(",", ":")).replace("<", "\\u003c") + ";\n" + _JS
    pin = b64encode(sha256(script.encode()).digest()).decode()
    return _PAGE.replace("@HASH@", pin).replace("@CODE@", script).encode()


_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; script-src 'sha256-@HASH@'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>Lantern Trail · Jeeves</title>
<style>
*{box-sizing:border-box}body{margin:0;color:#f4f9fa;background:#101d2c;font:16px/1.45 system-ui}
main{width:min(100%,850px);margin:auto;padding:clamp(10px,2vw,22px)}header,.row{display:flex;align-items:center;
justify-content:space-between;gap:9px;flex-wrap:wrap}h1{font:32px Georgia,serif;margin:0}
small,label,p{color:#bed1dc;font-size:14px}small{letter-spacing:.1em}strong{color:#ffdc89}
button,select,a{font:inherit;color:#fff;border:1px solid #55748a;border-radius:8px;background:#20384b;
padding:8px 12px;cursor:pointer;text-decoration:none}button[aria-pressed=true],a{color:#152536;background:#98efcc}
:focus-visible,button:hover,a:hover{outline:2px solid #8feaca;outline-offset:2px}
nav{display:flex;gap:6px}canvas{width:100%;display:block;border-radius:10px;image-rendering:pixelated;margin:13px 0;
touch-action:none;cursor:crosshair;border:1px solid #446171}#tools{display:flex;gap:10px;flex-wrap:wrap;align-items:center}
select{text-transform:capitalize}#status{margin:8px 0;color:#ffdc89}p{margin:6px 0}[hidden]{display:none!important}
</style></head><body><main>
<header><div><small id="who"></small><h1>Lantern Trail</h1></div><nav aria-label="Activity">
<button id="play" aria-pressed="true">Play</button><button id="inspect" aria-pressed="false">Inspect</button></nav></header>
<canvas tabindex="0" aria-label="Lantern field. Use arrow keys to collect the six lights." id="field" width="640" height="288"></canvas>
<div id="tools" hidden><label>Animation <select id="cycle"></select></label>
<button id="previous">Back</button><button id="pause">Pause</button><button id="next">Next</button>
<label><input id="mask" type="checkbox"> Hitboxes</label></div>
<div class="row"><strong id="status" role="status"></strong><div><button id="reset">Restart</button></div></div>
<div class="row"><label>Palette <select id="skin"></select></label><a id="png" download>Save PNG</a></div>
<p id="help">Collect six lights. Press the arrow keys or tap the field to move. C swaps colours. R restarts.</p>
</main><script>@CODE@</script></body></html>"""


_JS = r"""
const $=id=>document.getElementById(id), canvas=$('field'), ctx=canvas.getContext('2d');
const keys=new Set(), images={}, help=$('help').textContent, names=Object.keys(data.skins);
ctx.imageSmoothingEnabled=false;
for(const name of names){
 const im=new Image();im.src='data:image/png;base64,'+data.skins[name];images[name]=im;
 $('skin').add(new Option(name,name));
}
$('who').textContent=data.title;
for(const name of Object.keys(data.animations))$('cycle').add(new Option(name.replaceAll('_',' '),name));
$('cycle').value='east';
let inspecting=false, paused=false, anim='', frame=0, tick=0, last=0, elapsed=0, x,y,target,lights;
function restart(){
 x=320;y=90;lights=data.lights.slice();target=null;keys.clear();elapsed=0;anim='';frame=tick=0;
}
function swap(){
 const name=$('skin').value;
 $('png').href=images[name].src;$('png').download=name+'-atlas.png';
}
function view(on){
 inspecting=on;anim='';keys.clear();target=null;frame=tick=0;
 $('tools').hidden=!on;$('reset').hidden=on;$('play').setAttribute('aria-pressed',!on);
 $('inspect').setAttribute('aria-pressed',on);
 canvas.setAttribute('aria-label',on?'Animation frames and collision rectangles':'Lantern field. Use arrows to collect lights.');
 $('help').textContent=on?'The amber outline marks a frame on the exported sheet. Step through its timing and collision mask.':help;
}
function pause(on){paused=on;$('pause').textContent=on?'Resume':'Pause'}
function step(delta){
 pause(true);const n=data.animations[$('cycle').value].length;
 frame=(frame+delta+n)%n;tick=0;
}
$('previous').onclick=()=>step(-1);$('next').onclick=()=>step(1);$('pause').onclick=()=>pause(!paused);
$('play').onclick=()=>view(false);$('inspect').onclick=()=>view(true);
$('skin').onchange=swap;$('cycle').onchange=()=>{frame=tick=0};
$('reset').onclick=restart;
const controls={ArrowUp:[0,-1],ArrowDown:[0,1],ArrowLeft:[-1,0],ArrowRight:[1,0]};
document.addEventListener('keydown',e=>{
 if(e.altKey||e.metaKey||e.ctrlKey||e.target.matches('select,input'))return;
 if(!inspecting&&Object.hasOwn(controls,e.key)){e.preventDefault();target=null;keys.add(e.key)}
 if(e.repeat)return;
 if(e.key.toLowerCase()==='c'){$('skin').selectedIndex=1-$('skin').selectedIndex;swap()}
 if(!inspecting&&e.key.toLowerCase()==='r')restart()
});
document.addEventListener('keyup',e=>keys.delete(e.key));
window.addEventListener('blur',()=>{keys.clear();target=null});
canvas.onpointerdown=e=>{
 if(inspecting)return;
 const r=canvas.getBoundingClientRect();canvas.focus();keys.clear();
 target=[(e.clientX-r.left)*640/r.width,(e.clientY-r.top)*288/r.height+40]
};
function update(ms){
 if(inspecting)return $('cycle').value;
 if(!lights.length)return 'idle';
 elapsed+=ms;
 let dx=0,dy=0;
 for(const k of keys){dx+=controls[k][0];dy+=controls[k][1]}
 if(target){dx=target[0]-x;dy=target[1]-y}
 const length=Math.hypot(dx,dy),dist=target?Math.min(ms*.15,length):ms*.15;
 if(length>0){
  x=Math.max(24,Math.min(616,x+dx*dist/length));
  y=Math.max(64,Math.min(304,y+dy*dist/length));
 }
 if(target&&(length<=dist||x===24&&dx<0||x===616&&dx>0||y===64&&dy<0||y===304&&dy>0))target=null;
 lights=lights.filter(([u,v])=>Math.hypot(u-x,v-y)>24);
 return length&&lights.length?data.directions[(Math.round(Math.atan2(dy,dx)*4/Math.PI)+8)%8]:'idle'
}
function box(colour,x,y,w,h){ctx.fillStyle=colour;ctx.fillRect(x,y,w,h)}
function draw(time){
 const ms=last?Math.min(64,time-last):0;last=time;
 const action=update(ms);
 if(anim!==action){anim=action;frame=tick=0}
 const ids=data.animations[anim],im=images[$('skin').value];
 if(!inspecting||!paused)tick+=ms;
 while(tick>=data.frames[ids[frame]][1]){tick-=data.frames[ids[frame]][1];frame=(frame+1)%ids.length}
 const [rect,delay,mask]=data.frames[ids[frame]];
 let status='';
 if(inspecting){
  box('#132936',0,0,640,288);
  for(let i=0;i<16;i++)for(let j=0;j<16;j++)box((i+j)%2?'#284254':'#20394c',24+i*15,24+j*15,15,15);
  if(im.naturalWidth){
   ctx.drawImage(im,...rect,24,24,240,240);
   const k=260/im.naturalWidth;
   ctx.drawImage(im,322,14,260,260);
   ctx.strokeStyle='#ffd477';ctx.strokeRect(322+rect[0]*k,14+rect[1]*k,rect[2]*k,rect[3]*k);
  }
  if($('mask').checked){
   ctx.strokeStyle='#fff5a9';
   for(const [a,b,c,d] of mask)ctx.strokeRect(24+a*15,24+b*15,c*15,d*15);
  }
  const cue=data.cues[anim+':'+frame];
  status=(frame+1)+' / '+ids.length+' · '+delay+' ms · '+mask.length+' boxes'+(cue?' · '+cue[0][1].replace('_',' '):'');
 }else{
  box('#1b4144',0,0,640,288);
  for(let i=0;i<80;i++)box('#356255',i*107%640,5+i*89%270,4,2);
  for(const [u,v] of lights){
   box('#ecbd4533',u-13,v-53,26,26);box('#edb944',u-7,v-47,14,14);box('#fff2ba',u-4,v-44,8,8)
  }
  box('#102e39',x-18,y-23,36,7);
  if(im.naturalWidth)ctx.drawImage(im,...rect,Math.round(x)-24,Math.round(y)-64,48,48);
  status=lights.length?(6-lights.length)+' / 6 lights':'Trail complete! 6 / 6 lights · '+(elapsed/1000).toFixed(1)+' s';
 }
 if($('status').textContent!==status)$('status').textContent=status;
 requestAnimationFrame(draw)
}
restart();swap();requestAnimationFrame(draw);
"""
