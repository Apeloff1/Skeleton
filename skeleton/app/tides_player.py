"""Offline perspective renderer and integer-tick sailing controls for Tides."""
from __future__ import annotations

from base64 import b64encode
from hashlib import sha256
import json


def browser(game, models) -> bytes:
    payload = json.dumps([game, models], sort_keys=True, separators=(",", ":"), allow_nan=False)
    script = _PLAYER.replace("@PAYLOAD@", payload.replace("<", r"\u003c"))
    policy = b64encode(sha256(script.encode()).digest()).decode()
    return _PAGE.replace("@HASH@", policy).replace("@PLAYER@", script).encode()


_PAGE = """<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'sha256-@HASH@'; base-uri 'none'; form-action 'none'">
<title>Tides • Rescue sail</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#081a27;color:#fdf4dd;font:15px/1.4 system-ui,sans-serif}
main{width:min(1100px,100%);margin:auto;padding:clamp(9px,2.5vw,24px)}
header,section,nav,#actions,footer{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap}
header{margin-bottom:12px}h1,dl,dd,p{margin:0}h1{font:600 clamp(22px,3.4vw,34px)/1.2 Georgia,serif;letter-spacing:-.03em}
dl{display:flex;gap:clamp(12px,3vw,30px)}dt,small,button{font:700 12px/1.5 ui-monospace,monospace;letter-spacing:.075em;text-transform:uppercase}
dt,small{color:#76e5cd}dd{font-size:19px;font-weight:650;font-variant-numeric:tabular-nums}
#stage{position:relative;border-radius:16px;overflow:hidden;outline:1px solid #9cbac244}
canvas{display:block;width:100%;height:clamp(295px,53vh,620px)}
#meter{position:absolute;bottom:13px;height:8px;border-radius:4px;background:#05192fcc;left:13%;width:74%;border:1px solid #bedcee75}
#lane,#needle{position:absolute;height:100%}#lane{background:#55f4cf;border-radius:4px}
#needle{width:4px;transform:translateX(-2px);height:18px;bottom:-6px;background:#fff3c9;box-shadow:0 0 4px #2b1c13}
#banner{position:absolute;top:10px;left:10px;padding:5px 10px;background:#071a30c7;color:#fff6ed;border-radius:7px;font-weight:bold;font-size:13px}
section{padding:13px 0}#message{font-weight:650;color:#fbbf75}#instruments,footer{color:#a5bfcc;font-size:13px}
button{background:#18364b;border:1px solid #32516b;color:inherit;border-radius:9px;padding:11px 14px;cursor:pointer;touch-action:none;user-select:none;min-height:44px}
button:hover:enabled,button[aria-pressed=true],button.on{color:#7cf5d8;border-color:#7cf5d8}
button:focus-visible{outline:3px solid #ffe9a9}button:disabled{opacity:.45;cursor:default}
#launch{background:#77efcf;color:#042334;border-color:transparent}#launch:hover:enabled{background:#fff5d8;color:#081a27}
#helm{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:6px;flex:1;min-width:min(285px,100%)}
#helm button{padding:7px 4px}#actions{gap:6px}footer{margin-top:13px;border-top:1px solid #274051;padding-top:10px}
#course{height:3px;margin-top:3px;background:#29485a}#wake{height:100%;background:#79e3cc;width:0}
[hidden]{display:none!important}
@media(max-width:780px){dl{flex:1;justify-content:space-between}header>div{width:100%}header{gap:6px}
dt,small,button{font-size:11px}dd{font-size:16px}button{padding:9px}#actions{width:100%}#actions button{flex:1}
section{gap:4px;padding:9px 0}#message{width:100%}#instruments{font-size:12px}canvas{height:clamp(270px,46vh,470px)}}
</style></head><body>
<main><header><div><small id="edition"></small><h1 id="name"></h1></div>
<dl><div><dt>Rescued</dt><dd id="crew"></dd></div><div><dt>Hull</dt><dd id="hull"></dd></div>
<div><dt>Points</dt><dd id="score"></dd></div><div><dt>Time</dt><dd id="time"></dd></div></dl></header>
<div id="stage"><canvas id="sea" role="img" aria-label="Your boat approaches a raft between a red and a green buoy."></canvas>
<div id="banner"></div><div id="meter" aria-hidden="true"><i id="lane"></i><i id="needle"></i></div></div>
<div id="course"><div id="wake"></div></div>
<section><p id="message" role="status"></p><p id="instruments"></p></section>
<nav aria-label="Sailing controls"><div id="helm"><button data-key="a">◀ Left</button><button data-key="d">Right ▶</button><button data-key="s">Ease ↓</button><button data-key="w">Full ↑</button></div>
<div id="actions"><button id="launch">Launch</button><button id="guide" aria-pressed="true">Guide</button><button id="retry">Retry</button><button id="replay" disabled>Replay</button></div></nav>
<footer><p>Steer between the buoys. Center hits earn 30 extra points. Full sail adds 20.</p>
<p>WASD / arrows · Space to pause · H guide · R restart</p></footer></main>
<script>@PLAYER@</script></body></html>"""


_PLAYER = r"""'use strict';
const [game,models]=@PAYLOAD@;
const $=id=>document.getElementById(id), canvas=$('sea'), ctx=canvas.getContext('2d');
const clamp=(v,lo,hi)=>Math.max(lo,Math.min(hi,v)), cfg=game.settings, finish=game.gates.at(-1).z;
const held=new Set(), touches=new Map();
let state, guide=true, replaying=false, tape=[], clock=0, last=0, elapsed=0, W=0, H=0;
$('name').textContent=game.title;
$('edition').textContent='Tides  /  '+cfg.hull+' · '+cfg.weather+' · '+cfg.sky+' · '+cfg.seed;
function reset(watch=false){
  if(!watch)tape=[];
  replaying=watch;clock=0;clearKeys();
  state={x:0,z:0,v:0,speed:0,lives:game.lives,i:0,ticks:0,score:0,phase:watch?'running':'ready'};
  status(watch?'Replaying your route':'Bring every crew home. Launch to set sail.');
}
function status(text){
  $('message').textContent=text;
  const phase=state.phase;
  $('launch').textContent=({ready:'Launch',paused:'Resume',won:'Again',lost:'Again',running:'Pause'})[phase];
  $('replay').disabled=!(phase==='won'||phase==='lost')||!tape.length;
  $('guide').setAttribute('aria-pressed',String(guide));
  update();
}
function update(){
  const s=state, g=game.gates[s.i]||game.gates.at(-1);
  $('hull').textContent=s.lives+' / '+game.lives;$('crew').textContent=s.i+' / '+game.gates.length;
  $('score').textContent=s.score;$('time').textContent=(s.ticks/30).toFixed(1)+'s';
  $('meter').hidden=!guide||s.phase==='won';
  $('lane').style.left=50+(g.x-g.width)/320+'%';$('lane').style.width=g.width/160+'%';
  $('needle').style.left=50+s.x/320+'%';$('wake').style.width=Math.min(100,s.z/finish*100)+'%';
  const dist=Math.max(0,Math.ceil((g.z-s.z)/1000)),dx=g.x-s.x;
  $('banner').textContent=s.phase==='won'?'Safe harbor':s.phase==='lost'?'Hull breached':
    (replaying?'Replay · ':'')+'Raft '+(s.i+1)+' · '+dist+' m'+(!guide?'':Math.abs(dx)<g.width?' · on course':dx<0?' · ◀ left':' · right ▶');
  $('instruments').textContent=(s.speed*.03).toFixed(1)+' m/s   ·   Wind '+(g.east<0?'← ':'→ ')+Math.abs(g.east).toFixed(1)+' m/s   ·   Tide '+game.tide.toFixed(2)+' m';
}
function tick(steer,trim){
  const s=state;if(s.phase!=='running')return;
  if(replaying){[steer,trim]=tape[s.ticks]}else tape.push([steer,trim]);
  const g=game.gates[s.i];
  s.v+=clamp(steer*game.turn-s.v,-game.accel,game.accel);
  s.x=clamp(s.x+s.v+g.drift,-16000,16000);
  s.speed=game.speed+g.drive+trim*100;
  s.z+=s.speed;s.ticks++;
  if(s.z<g.z)return;
  const error=Math.abs(s.x-g.x);
  if(error>g.width){
    s.lives--;s.speed=0;s.v=0;
    if(!s.lives){s.phase='lost';status('Out of attempts. Retry to sail again.');return}
    const prev=game.gates[s.i-1];
    s.x=prev?.x||0;s.z=prev?.z||0;
    status('Missed raft · Hull −1 · Try this leg again');
    return;
  }
  const reward=100+(error<=900?30:0)+(trim>0?20:0);
  s.score+=reward;s.i++;
  if(s.i===game.gates.length){
    s.phase='won';s.speed=0;
    status('All crews safe · '+s.score+' points · '+(s.ticks/30).toFixed(1)+' seconds');
  }else status('Crew rescued · +'+reward+' points');
}
function toggle(){
  if(['won','lost'].includes(state.phase))reset();
  state.phase=state.phase==='running'?'paused':'running';
  clearKeys();clock=0;status(state.phase==='running'?(replaying?'Replaying your route':'Keep the raft between the buoys ahead'):'Paused · Resume when ready');
}
function clearKeys(){
  touches.clear();held.clear();for(const b of $('helm').children)b.classList.remove('on');
}
$('launch').onclick=toggle;
$('guide').onclick=()=>{guide=!guide;status($('message').textContent)};
$('retry').onclick=()=>reset();
$('replay').onclick=()=>reset(true);
const aliases={arrowup:'w',arrowleft:'a',arrowright:'d',arrowdown:'s'};
function keyEvent(e){
  if(e.ctrlKey||e.metaKey||e.altKey)return;
  const raw=e.key.toLowerCase(),k=aliases[raw]||raw;
  if(!['a','d','s','w',' ','h','r'].includes(k))return;
  e.preventDefault();
  if(e.type==='keyup'){held.delete(k);return}
  if(e.repeat)return;
  if(k===' ')toggle();else if(k==='r')reset();else if(k==='h')$('guide').click();
  else{if(state.phase==='ready')toggle();held.add(k)}
}
document.addEventListener('keydown',keyEvent);document.addEventListener('keyup',keyEvent);
for(const b of $('helm').children){
  b.onpointerdown=e=>{
    if(state.phase==='ready')toggle();
    b.setPointerCapture(e.pointerId);touches.set(e.pointerId,b.dataset.key);b.classList.add('on');
  };
  b.onpointercancel=b.onlostpointercapture=b.onpointerup=e=>{touches.delete(e.pointerId);b.classList.remove('on')};
}
function suspend(){clearKeys();if(state.phase==='running')toggle()}
window.addEventListener('blur',suspend);document.addEventListener('visibilitychange',()=>{if(document.hidden)suspend()});
function resize(){
  const dpr=Math.min(devicePixelRatio||1,2);
  W=canvas.clientWidth;H=canvas.clientHeight;
  canvas.width=Math.round(W*dpr);canvas.height=Math.round(H*dpr);
  ctx.setTransform(dpr,0,0,dpr,0,0);
}
new ResizeObserver(resize).observe(canvas);
function poly(points,fill){
  ctx.beginPath();for(const [x,y] of points)ctx.lineTo(x,y);
  ctx.closePath();ctx.fillStyle=fill;ctx.fill();
}
function dot(x,y,r,fill){
  ctx.beginPath();ctx.arc(x,y,r,0,Math.PI*2);ctx.fillStyle=fill;ctx.fill();
}
function render(){
  if(!W||!H)return;
  const s=state,t=elapsed,night=cfg.sky==='midnight';
  const horizon=H*.265,lens=H*.89,camX=s.x/1000,camZ=s.z/1000-14;
  const water='#'+game.water,light='#'+game.horizon;
  const sky=ctx.createLinearGradient(0,0,0,horizon);
  sky.addColorStop(0,'#'+game.top);sky.addColorStop(1,light);
  ctx.fillStyle=sky;ctx.fillRect(0,0,W,horizon+1);
  if(night)for(let i=0;i<84;i++)dot((i*39.41%100)*.01*W,(i*47.33%100)*.009*horizon,.88,'#ffffffad');
  const sunX=.65*W-camX*1.3,sunY=horizon*(cfg.sky==='noon'?.32:.60);
  for(let i=3;i>0;i--)dot(sunX,sunY,H*(.042+i*.022),'#'+game.sun+'1d');
  dot(sunX,sunY,H*.052,'#'+game.sun);
  for(let i=0;i<14;i++){
    const x=((i*117+t*4)%(W+180))-90,y=(.15+(i*51%87)/120)*horizon;
    poly([[x-75,y],[x-21,y-3],[x+18,y-10],[x+54,y-9],[x+78,y]],'#fce4de33');
  }
  for(let j=0;j<2;j++){
    const ridge=[[0,horizon+1]];
    for(let i=0;i<=25;i++){
      const level=1+Math.sin(i*4+j)+.75*Math.cos(i*2.72);
      ridge.push([W*i/25,horizon-5-H*(.017+j*.007)*level]);
    }
    poly([...ridge,[W,horizon+1]],j?'#2c496188':'#624e705e');
  }
  const ocean=ctx.createLinearGradient(0,horizon,0,H);
  ocean.addColorStop(0,light);ocean.addColorStop(.12,water);ocean.addColorStop(1,night?'#081627':'#062f47');
  ctx.fillStyle=ocean;ctx.fillRect(0,horizon,W,H);
  function project(x,y,z){
    const q=lens/(z-camZ);return [W/2+(x-camX)*q,horizon+(8-y)*q];
  }
  // Sun glints and individual patches of wave crests, anchored in sea space.
  for(let i=0;i<240;i++){
    const depth=9.4+((i*8.095-camZ)%62+62)%62;
    const k=lens/depth,sy=horizon+(8+game.waves*Math.sin(t*2.4+i*7))*k;
    const sx=i%3===0?sunX+Math.sin(i*7.77+t*.71)*k*3.7:W*((i*.6123)%1)-camX*k%W*.15;
    const glow=i%3===0?'#'+game.sun+(game.shine>2?'5b':'32'):i%2?'#9ee4f337':'#072b491a';
    poly([[sx-k*.8,sy],[sx+k*.2,sy-k*.077],[sx+k*.84,sy],[sx,sy+k*.058]],glow);
  }
  for(const side of [-1,1]){
    const wake=[];
    for(let i=0;i<14;i++){
      const span=i*.37, wave=Math.sin(t*6-i)*.034;
      wake.push(project(camX+side*(.53+span*.37+wave)-span*s.v*.002,.08,s.z/1000-span));
    }
    for(let i=13;i>=0;i--){
      const span=i*.37;
      wake.push(project(camX+side*(.48+span*.28)-span*s.v*.002,.08,s.z/1000-span));
    }
    poly(wake,'#b5ffef91');
  }
  const faces=[];
  function mesh(name,x,z,heave=0,roll=0,turn=0){
    const depth=z-camZ;
    if(depth<4||depth>game.visibility+15)return;
    const cr=Math.cos(roll),sr=Math.sin(roll),ca=Math.cos(turn),sa=Math.sin(turn);
    const fade=clamp((depth-29)/(game.visibility-26),0,.87);
    for(const [color,...vs] of models[name]){
      const screen=[];let total=0;
      for(const [u,y,w] of vs){
        const rx=u*cr+y*sr,rz=z+w*ca-rx*sa;
        if(rz<=camZ+1)break;
        total+=rz;
        screen.push(project(x+rx*ca+w*sa,heave+y*cr-u*sr,rz));
      }
      if(screen.length===3&&!screen.every(p=>p[0]<-5)&&!screen.every(p=>p[0]>W+5))faces.push([total,screen,'#'+color,fade]);
    }
  }
  for(const [x,z,k] of game.islands)mesh('land'+k,x,z);
  for(let i=s.i;i<game.gates.length;i++){
    const g=game.gates[i],z=g.z/1000,x=g.x/1000,w=g.width/1000;
    const bob=game.waves*Math.sin(t*2.7+i);
    mesh('left',x-w,z,bob);mesh('right',x+w,z,-bob);mesh('raft',x,z,bob,.08*Math.cos(t*1.8));
    if(i===s.i&&guide){
      const start=s.z/1000, span=z-start;
      for(let j=1;j<14;j++){
        const f=j/14,p=project(camX+(x-camX)*f,.16,start+span*f);
        dot(...p,1.8,'#abffdecd');
      }
    }
  }
  mesh('boat',camX,s.z/1000,Math.sin(t*2)*game.waves,.046*Math.sin(t*1.9)-s.v*.00084,s.v*.00109);
  faces.sort((a,b)=>b[0]-a[0]);
  for(const [,points,fill,fade] of faces){
    poly(points,fill);ctx.strokeStyle=fill;ctx.lineWidth=.45;ctx.stroke();
    if(fade>.02){ctx.globalAlpha=fade;ctx.fillStyle=light;ctx.fill();ctx.globalAlpha=1}
  }
  if(cfg.weather==='squall'){
    ctx.strokeStyle='#dcf6fc69';ctx.lineWidth=1;ctx.beginPath();
    const wind=(game.gates[s.i]||game.gates.at(-1)).east;
    for(let i=0;i<104;i++){
      const x=((i*43.75+t*wind*20)%W+W)%W,y=(i*72.4+t*480)%H;
      ctx.moveTo(x,y);ctx.lineTo(x+wind, y+12);
    }
    ctx.stroke();
  }
}
function frame(ms){
  const dt=last?Math.min((ms-last)/1000,.15):0;last=ms;
  if(state.phase==='running'){
    const k=new Set([...held,...touches.values()]);
    clock+=dt*30;
    while(clock>=1&&state.phase==='running'){
      tick(+k.has('d')-k.has('a'),+k.has('w')-k.has('s'));clock--;
    }
    update();
  }
  if(state.phase!=='paused'){elapsed+=dt;render()}
  requestAnimationFrame(frame);
}
resize();reset();requestAnimationFrame(frame);
"""
