"""Local viewers for the exact GLBs and body placements approved in the prop workshop."""
from __future__ import annotations

from base64 import b64encode
from hashlib import sha256
import json


def godot_files(span, height):
    return {
        "project.godot": """config_version=5

[application]
config/name="Jeeves Prop Workshop"
run/main_scene="res://workshop.tscn"

[rendering]
renderer/rendering_method="gl_compatibility"
renderer/rendering_method.mobile="gl_compatibility"
environment/defaults/default_clear_color=Color(0.058, 0.094, 0.133, 1)
""",
        "workshop.tscn": """[gd_scene load_steps=6 format=3]

[ext_resource type="Script" path="res://workshop.gd" id="1"]
[ext_resource type="PackedScene" path="res://game/frontier/mesh_placements.tscn" id="2"]

[sub_resource type="BoxShape3D" id="Floor"]
size = Vector3(80, 0.2, 80)

[sub_resource type="StandardMaterial3D" id="Slate"]
albedo_color = Color(0.15, 0.21, 0.28, 1)

[sub_resource type="BoxMesh" id="Board"]
size = Vector3(80, 0.2, 80)
material = SubResource("Slate")

[node name="Workshop" type="Node3D"]
script = ExtResource("1")

[node name="Props" parent="." instance=ExtResource("2")]

[node name="Floor" type="StaticBody3D" parent="."]
position = Vector3(0, -0.1, 0)

[node name="Shape" type="CollisionShape3D" parent="Floor"]
shape = SubResource("Floor")

[node name="Surface" type="MeshInstance3D" parent="Floor"]
mesh = SubResource("Board")

[node name="Camera" type="Camera3D" parent="."]
current = true
fov = 44.0
near = 0.01

[node name="Key" type="DirectionalLight3D" parent="."]
rotation_degrees = Vector3(-52, -40, 0)
light_energy = 1.8
shadow_enabled = true

[node name="Fill" type="DirectionalLight3D" parent="."]
rotation_degrees = Vector3(-20, 148, 0)
light_color = Color(0.47, 0.74, 1, 1)
light_energy = 0.9

[node name="Legend" type="Label" parent="."]
offset_left = 20.0
offset_top = 18.0
theme_override_colors/font_shadow_color = Color(0, 0, 0, 1)
theme_override_font_sizes/font_size = 18
text = "Arrows  Orbit     Wheel  Zoom     Space  Launch     R  Reset"
""",
        "workshop.gd": _GODOT.replace("@SPAN@", str(span / 1000)).replace("@MID@", str(height / 2000)),
        "README.txt": (
            "Open index.html in a modern browser to inspect the geometry or download the current GLB.\n"
            "To test physics, import project.godot in Godot 4, allow the GLBs to import and press F5.\n"
            "Use the arrow keys or drag to orbit, scroll to zoom, Space to launch, R to reset.\n"
            "Drop game/frontier/meshes/prop.physics.tscn into another scene for a single rigid body.\n"
            "Copy the full game/frontier/meshes directory to the same location in the destination project.\n"
            "Authored parameter records and a copy of the original settings are included in this archive.\n"
        ),
    }


_GODOT = """extends Node3D

const SPAN = @SPAN@
const CENTER = Vector3(0, @MID@, 0)
var yaw := 0.55
var pitch := 0.42
var distance_factor := 1.72

func _ready() -> void:
    for prop in $Props.get_children():
        prop.freeze = true
    _frame()

func _frame() -> void:
    pitch = clampf(pitch, 0.03, 1.5)
    distance_factor = clampf(distance_factor, 0.55, 9.0)
    var direction := Vector3(sin(yaw)*cos(pitch), sin(pitch), cos(yaw)*cos(pitch))
    $Camera.position = CENTER + direction * SPAN * distance_factor
    $Camera.look_at(CENTER)

func _process(delta: float) -> void:
    yaw += Input.get_axis("ui_left", "ui_right") * delta
    pitch += Input.get_axis("ui_down", "ui_up") * delta
    _frame()

func _unhandled_input(event: InputEvent) -> void:
    if event is InputEventMouseMotion and event.button_mask & MOUSE_BUTTON_MASK_LEFT:
        yaw -= event.relative.x * 0.008
        pitch += event.relative.y * 0.008
    if event is InputEventMouseButton and event.pressed:
        if event.button_index == MOUSE_BUTTON_WHEEL_UP:
            distance_factor /= 1.12
        if event.button_index == MOUSE_BUTTON_WHEEL_DOWN:
            distance_factor *= 1.12
    if event is InputEventKey and event.pressed and not event.echo:
        if event.keycode == KEY_R:
            get_tree().reload_current_scene()
        elif event.keycode == KEY_SPACE:
            for prop in $Props.get_children():
                prop.freeze = false
                prop.sleeping = false
                var speed := sqrt(SPAN * 5.0)
                prop.linear_velocity = Vector3(0.08 * sin(prop.get_index()), 1, 0) * speed
                prop.angular_velocity = Vector3(0.3, 1.4, 0.2)
"""


def render(fields, variants, points, span, height, mass):
    obj = dict(models=[b64encode(data).decode("ascii") for data in variants],
               points=points, span=span, height=height, mass=round(mass, 2), settings=fields)
    data = json.dumps(obj, separators=(",", ":"), sort_keys=True).replace("<", "\\u003c")
    script = "const model=" + data + ";\n" + _VIEW
    pin = b64encode(sha256(script.encode()).digest()).decode("ascii")
    return _HTML.replace("@HASH@", pin).replace("@SCRIPT@", script)


_HTML = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none';style-src 'unsafe-inline';script-src 'sha256-@HASH@';base-uri 'none';form-action 'none'">
<title>Jeeves · Prop Workshop</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#0d1720;color:#f6fbff;font:16px/1.5 system-ui}
main{max-width:74rem;margin:auto;padding:clamp(12px,4vw,42px)}
header,nav,footer{display:flex;align-items:center;gap:10px;flex-wrap:wrap;justify-content:space-between}
header{margin-bottom:1.25rem}small{color:#85e9dc;letter-spacing:.12em}h1,p{margin:0}
h1{font:normal clamp(28px,5vw,48px) Georgia,serif;text-transform:capitalize}
p{color:#b5c8d8}#panel{position:relative;isolation:isolate}canvas{width:100%;display:block;
height:clamp(275px,55vh,720px);border-radius:18px;background:radial-gradient(ellipse at 50% 0%,#2d495a,#101c2c 90%);
touch-action:none;cursor:grab}canvas:active{cursor:grabbing}
button,select{padding:9px 13px;background:#183149;border:1px solid #405971;border-radius:9px;
color:inherit;cursor:pointer;font:inherit}button:hover,select:hover{border-color:#88e6ce}
button[aria-pressed=true],#save{background:#8fe5cf;color:#102825}button:focus-visible,select:focus-visible,
canvas:focus-visible{outline:3px solid #ffc379;outline-offset:2px}
nav{justify-content:flex-start;margin:1.25rem 0}footer{color:#adc2d8;font-size:.9rem}
#count{color:#ffe4ac}label{display:flex;gap:7px;align-items:center;flex-wrap:wrap}
</style></head><body><main>
<header><div><small>JEEVES &nbsp; / &nbsp; PROP WORKSHOP</small><h1 id="title"></h1><p id="stats"></p></div>
<button id="save">Download GLB</button></header>
<div id="panel"><canvas tabindex="0" aria-label="3D prop. Drag or use arrow keys to orbit. Plus and minus zoom."></canvas></div>
<nav><button id="left" aria-label="Rotate left">Left</button><button id="right" aria-label="Rotate right">Right</button>
<button id="spin" aria-pressed="false">Turntable</button><button id="wire" aria-pressed="false">Edges</button>
<button id="reset">Reset</button><label>Zoom<input type="range" id="zoom" min="55" max="220" value="100"></label>
<label>Geometry <select id="detail"></select></label></nav>
<footer><span id="count" role="status"></span><span>Drag to orbit. Open the Godot project to test physics.</span></footer>
</main><script>@SCRIPT@</script></body></html>"""

# Decode the same indexed geometry, normals and PBR controls that Godot imports.
# The viewer uses a CPU projection for offline laptops with WebGL disabled.
_VIEW = r"""
const by=id=>document.getElementById(id), canvas=document.querySelector("canvas");
const ctx=canvas.getContext("2d"), settings=model.settings, detail=by("detail"), zoom=by("zoom");
const decoded=model.models.map(encoded=>{
 const bytes=Uint8Array.from(atob(encoded),c=>c.charCodeAt(0));
 const start=20+new DataView(bytes.buffer).getUint32(12,true);
 const doc=JSON.parse(new TextDecoder().decode(bytes.subarray(20,start)));
 function attr(i,Type){
  const view=doc.bufferViews[doc.accessors[i].bufferView];
  return new Type(bytes.buffer,start+8+view.byteOffset,view.byteLength/Type.BYTES_PER_ELEMENT)
 }
 const material=doc.materials[0].pbrMetallicRoughness;
 return {bytes,vertices:attr(0,Float32Array),normals:attr(1,Float32Array),faces:attr(3,Uint16Array),material};
});
const title=s=>s.charAt(0).toUpperCase()+s.slice(1);
by("title").textContent=settings.color+" "+settings.shape+" · "+settings.layout;
by("stats").textContent=title(settings.finish)+" / "+settings.size+" cm / "+model.mass+" kg each / "+settings.bounce+"% bounce";
decoded.forEach((data,i)=>detail.add(new Option(["Full","Medium","Low"][i],i)));
detail.disabled=decoded.length===1;
let yaw=.58, pitch=.44, spin=false, wire=false, lastTime=0, drag=null, waiting=false;
function draw(){
 waiting=false;
 const data=decoded[Number(detail.value)], {material,vertices,normals,faces}=data;
 const rect=canvas.getBoundingClientRect(), ratio=Math.min(2,window.devicePixelRatio||1);
 const width=Math.max(1,Math.round(rect.width*ratio)),height=Math.max(1,Math.round(rect.height*ratio));
 if(width!==canvas.width||height!==canvas.height){canvas.width=width;canvas.height=height}
 ctx.clearRect(0,0,width,height);
 const scale=.72*Math.min(width,height)/model.span*Number(zoom.value)/100;
 const cx=Math.cos(yaw),sx=Math.sin(yaw),cy=Math.cos(pitch),sy=Math.sin(pitch);
 function rotate(x,y,z){
  const near=x*sx+z*cx;
  return [x*cx-z*sx,y*cy-near*sy,y*sy+near*cy];
 }
 function project(x,y,z){
  const [u,v,w]=rotate(x,y-model.height/2,z);
  return [width/2+u*scale,height/2-v*scale,w]
 }
 ctx.lineWidth=ratio;ctx.strokeStyle="#aacadd20";
 ctx.beginPath();
 const edge=model.span*1.3;
 for(let j=-12;j<=12;j++){
  const p=edge*j/12;
  for(const [a,b] of [[project(p,0,-edge),project(p,0,edge)],[project(-edge,0,p),project(edge,0,p)]]){
   ctx.moveTo(a[0],a[1]);ctx.lineTo(b[0],b[1]);
  }
 }
 ctx.stroke();
 const patches=[],tint=material.baseColorFactor.slice(0,3),rough=material.roughnessFactor,metal=material.metallicFactor;
 const transformed=[];
 for(let i=0;i<vertices.length;i+=3){
  transformed.push(rotate(normals[i],normals[i+1],normals[i+2]))
 }
 for(const [x,y,z] of model.points){
  const shadow=project(x,0,z),radius=scale*settings.size*6;
  ctx.fillStyle="rgba(4,12,20,.24)";ctx.beginPath();
  ctx.ellipse(shadow[0],shadow[1],radius,Math.max(.5,radius*sy),0,0,2*Math.PI);ctx.fill();
  const points=[];
  for(let i=0;i<vertices.length;i+=3)points.push(project(
   x+1000*vertices[i],y+1000*vertices[i+1],z+1000*vertices[i+2]));
  for(let i=0;i<faces.length;i+=3){
   const a=faces[i],b=faces[i+1],c=faces[i+2],A=points[a],B=points[b],C=points[c];
   if((B[0]-A[0])*(C[1]-A[1])>=(C[0]-A[0])*(B[1]-A[1]))continue;
   const normal=transformed[a].map((v,j)=>v+transformed[b][j]+transformed[c][j]);
   const len=Math.hypot(...normal)||1,[nx,ny,nz]=normal.map(v=>v/len);
   const key=Math.max(0,-nx*.5+ny*.68+nz*.52);
   const rim=Math.pow(1-Math.max(0,nz),3);
   const shine=Math.pow(Math.max(0,-nx*.29+ny*.39+nz*.87),5+80*(1-rough));
   const rgb=tint.map((v,j)=>Math.round(255*Math.min(1,
    (v*(.14+key*.91)+shine*(1-rough*.94)*(1-metal+metal*v)+rim*(.04+j*.06))**.5)));
   patches.push({A,B,C,z:A[2]+B[2]+C[2],fill:"rgb("+rgb.join(",")+")"});
  }
 }
 patches.sort((a,b)=>a.z-b.z);
 ctx.lineWidth=ratio*(wire?.95:.55);ctx.lineJoin="round";
 for(const {A,B,C,fill} of patches){
  ctx.beginPath();ctx.moveTo(A[0],A[1]);ctx.lineTo(B[0],B[1]);ctx.lineTo(C[0],C[1]);ctx.closePath();
  ctx.fillStyle=fill;ctx.fill();ctx.strokeStyle=wire?"#091728b0":fill;ctx.stroke();
 }
 const count=model.points.length+" × "+faces.length/3+" triangles · "+vertices.length/3+" vertices per prop";
 if(by("count").textContent!==count)by("count").textContent=count;
}
function request(){if(!waiting){waiting=true;requestAnimationFrame(draw)}}
function turn(x,y){yaw+=x;pitch=Math.max(.03,Math.min(1.48,pitch+y));request()}
function advance(t){
 if(!spin)return;
 if(lastTime&&!drag)turn(Math.min(60,t-lastTime)*.0006,0);
 lastTime=t;requestAnimationFrame(advance)
}
function stop(){spin=false;by("spin").setAttribute("aria-pressed","false")}
by("spin").onclick=()=>{
 if(spin){stop();return}
 spin=true;lastTime=0;by("spin").setAttribute("aria-pressed","true");requestAnimationFrame(advance)
};
by("wire").onclick=()=>{wire=!wire;by("wire").setAttribute("aria-pressed",String(wire));request()};
by("reset").onclick=()=>{
 stop();yaw=.58;pitch=.44;zoom.value=100;detail.value=0;wire=false;
 by("wire").setAttribute("aria-pressed","false");request()
};
by("left").onclick=()=>turn(-.26,0);by("right").onclick=()=>turn(.26,0);
detail.onchange=request;zoom.oninput=request;
canvas.onpointerdown=e=>{
 if(e.button!==0||drag)return;
 canvas.setPointerCapture(e.pointerId);drag=e;
};
canvas.onpointermove=e=>{
 if(!drag||drag.pointerId!==e.pointerId)return;
 turn((drag.clientX-e.clientX)*.009,(e.clientY-drag.clientY)*.009);drag=e
};
canvas.onlostpointercapture=()=>{drag=null};
canvas.onkeydown=e=>{
 const move={ArrowLeft:[-.13,0],ArrowRight:[.13,0],ArrowUp:[0,.09],ArrowDown:[0,-.09]}[e.key];
 if(move){e.preventDefault();turn(...move)}
 if(["+","=","-"].includes(e.key)){e.preventDefault();zoom.value=Number(zoom.value)+(e.key==="-"?-10:10);request()}
};
by("save").onclick=()=>{
 const file=decoded[Number(detail.value)];
 const link=document.createElement("a");
 link.href=URL.createObjectURL(new Blob([file.bytes],{type:"model/gltf-binary"}));
 link.download=settings.color+"-"+settings.shape+"-lod"+detail.value+".glb";
 link.click();setTimeout(()=>URL.revokeObjectURL(link.href),30000);
};
new ResizeObserver(request).observe(canvas);request()
"""
