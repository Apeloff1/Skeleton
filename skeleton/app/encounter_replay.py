"""A self-contained, read-only player for bounded encounter comparisons."""
from __future__ import annotations

import json


def page(routes: dict | list[dict]) -> str:
    if isinstance(routes, dict):
        routes = [routes]
    data = json.dumps(routes, allow_nan=False, separators=(",", ":")).replace("<", r"\u003c")
    return _PAGE.replace("__RUNS__", data)


_PAGE = r"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'">
<title>Salvage run &middot; Encounter lab</title>
<style>
*{box-sizing:border-box}body{background:#0d171b;color:#f2f4ed;font:16px system-ui,sans-serif;margin:0}
main{margin:0 auto;padding:clamp(12px,3vw,32px);max-width:920px}h1{font-size:clamp(30px,5vw,47px);margin:5px 0}
.eyebrow,time,.meter{font:600 14px ui-monospace,monospace;letter-spacing:.06em}
.eyebrow{color:#79ead3;text-transform:uppercase}p{line-height:1.5;margin:4px 0 15px;color:#c8d8dc}
button{cursor:pointer;font:inherit;background:#18272d;color:inherit;border:1px solid #43616b;
padding:9px 12px;border-radius:10px;min-height:44px}
button:hover,button[aria-pressed=true]{border-color:#79ead3;background:#193a39}
button:disabled{opacity:.5;cursor:default}button:focus-visible,input:focus-visible{outline:3px solid #ffe59c}
#routes{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(28%,120px),1fr));gap:8px}#routes button{text-align:left}
#routes b{display:block;font-size:18px;text-transform:capitalize}#routes span{font-size:14px;line-height:1.55}
#map{display:block;border:1px solid #365059;background:#102329;border-radius:14px;width:100%;margin:12px 0}
#play{background:#79ead3;color:#092728;font-weight:700;min-width:85px}#timeline{flex:1;min-width:40px;accent-color:#79ead3}
.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin:12px 0}.bar{flex-wrap:nowrap}
.meter{color:#c8d8dc;display:flex;justify-content:space-between;gap:8px;line-height:1.4;flex-wrap:wrap}
.runner{color:#79ead3}.enemy{color:#ffa481}.gate{color:#ffdb72}
footer{margin-top:17px;padding-top:15px;border-top:1px solid #365059}footer p{font-size:14px}
@media(max-width:540px){#routes button{padding:8px}#routes span{display:block}button{font-size:14px}
.marks{display:grid;grid-template-columns:repeat(2,1fr)}
.eyebrow,time,.meter{font-size:12px}.row{gap:6px}#play{min-width:62px}.meter{letter-spacing:0}}
</style></head><body><main>
<div class="eyebrow">Encounter lab &nbsp; / &nbsp; Offline replay</div>
<h1>Salvage run</h1>
<p id="brief"></p>
<div id="routes" aria-label="Compare routes" role="group"></div>
<div class="meter" style="margin-top:17px"><span class="runner">&#9679; Runner</span>
<span class="enemy">&#9670; Guard</span><span class="gate">&#9637; Exit</span><span id="tick"></span></div>
<canvas id="map" width="1720" height="800" role="img" aria-label="Map of the runner, guards and exit"></canvas>
<div class="meter"><span id="parts"></span><span id="pressure"></span><span id="state"></span></div>
<p style="margin-top:10px"><b class="runner">Jeeves</b> &nbsp; <span id="cue"></span></p>
<div class="row bar">
<button id="play">Play</button>
<input type="range" aria-label="Simulation tick" min="0" step="1" id="timeline">
<time id="clock"></time>
</div>
<div class="row marks"><button id="packed">Cargo ready</button><button id="alert">First alert</button>
<button id="near">Closest pass</button><button id="finish">Finish</button></div>
<p id="insight" aria-live="polite"></p>
<footer><p id="setup"></p><button id="download">Save route data</button></footer>
</main><script type="application/json" id="data">__RUNS__</script>
<script>
'use strict';
const el=id=>document.getElementById(id),runs=JSON.parse(el('data').textContent);
const canvas=el('map'),ctx=canvas.getContext('2d'),slider=el('timeline'),play=el('play');
const mint='#79ead3',coral='#ffa481',gold='#ffdb72';
let run, timer=0, start=0;
const small=matchMedia('(max-width:540px)');
canvas.height=small.matches?1110:800;
small.onchange=()=>{canvas.height=small.matches?1110:800;show(+slider.value)};
function draw(frame){
 const s=run.settings, W=canvas.width,H=canvas.height;
 const scale=Math.min(W/(s.distance+5),H/19);
 const X=x=>W/2+(x-s.distance/2)*scale,Y=y=>H/2-y*scale;
 function line(pts,color,width,dashes=[]){
   ctx.beginPath();for(const [x,y] of pts)ctx.lineTo(X(x),Y(y));
   ctx.setLineDash(dashes);ctx.lineWidth=width;ctx.strokeStyle=color;ctx.stroke();ctx.setLineDash([]);
 }
 function disk(x,y,r,color){
   ctx.beginPath();ctx.arc(X(x),Y(y),r*scale,0,Math.PI*2);ctx.fillStyle=color;ctx.fill();
 }
 ctx.clearRect(0,0,W,H);
 for(let y=-18;y<=18;y+=2)line([[-24,y],[72,y]],'#213b42',2);
 for(let x=-24;x<=72;x+=2)line([[x,-18],[x,18]],'#213b42',2);
 for(const x of [s.distance/3,2*s.distance/3])line([[x,-18],[x,18]],'#446369',3,[9,12]);
 const lane={direct:0,north:5,south:-5}[s.route];
 line([[0,0],[s.distance/2,lane],[s.distance,0]],'#9cb6bb',4,[10,10]);
 disk(s.distance,0,1.25,'#ffdb7224');
 for(const x of [-.4,0,.4])line([[s.distance+x,-.75],[s.distance+x,.75]],gold,8);
 const paths=run.frames.slice(0,frame.tick+1);
 ctx.font='600 34px monospace';ctx.textAlign='center';ctx.fillStyle='#76929a';
 for(const [i,word] of ['START','MIDDLE','EXIT'].entries())ctx.fillText(word,X(s.distance*(2*i+1)/6),H-22);
 for(const [name,[x,y]] of Object.entries(frame.positions)){
   if(name==='runner')continue;
   const chasing=frame.chasing.includes(name);
   if(!chasing)disk(x,y,s.sight,'#ffa48110');
   line(paths.map(f=>f.positions[name]),'#f37e6077',5);
   const r=.62;
   line([[x,y+r],[x+r,y],[x,y-r],[x-r,y],[x,y+r]],coral,5);
   if(chasing){ctx.fillStyle=coral;ctx.fill()}
 }
 line(paths.map(f=>f.positions.runner),mint,6);
 const [x,y]=frame.positions.runner;
 disk(x,y,.57,'#0c2729');disk(x,y,.48,mint);
 line([[x-.2,y],[x+.19,y]],'#0c2729',6);
}
function show(n){
 const f=run.frames[n];slider.value=n;
 el('tick').textContent='Tick '+n;
 el('clock').textContent=(n/run.hz).toFixed(2)+'s / '+(run.tick/run.hz).toFixed(2)+'s';
 el('parts').textContent='Parts '+f.parts+'/'+run.settings.cargo;
 el('pressure').textContent='Chasing '+f.chasing.length+'/'+run.settings.guards;
 el('state').textContent=n===run.tick?run.status.toUpperCase():f.parts===run.settings.cargo?'Running':'Scavenging';
 const cues={'find parts':'Find parts near the start.', 'keep scavenging':'Keep scavenging.',
             'extract now':'Make for the exit.'};
 el('cue').textContent=n===run.tick?run.advice:(cues[f.cue]||'Watch for guards.');
 draw(f);
}
function pause(){cancelAnimationFrame(timer);timer=0;play.textContent='Play'}
function step(t){
 const tick=Math.min(run.tick,Math.max(0,Math.floor((t-start)*run.hz/1000)));
 if(tick!==+slider.value)show(tick);if(tick===run.tick)pause();else timer=requestAnimationFrame(step);
}
play.onclick=()=>{
 if(timer){pause();return}
 if(+slider.value===run.tick)show(0);
 start=performance.now()-(+slider.value*1000/run.hz);
 play.textContent='Pause';timer=requestAnimationFrame(step);
};
slider.oninput=()=>{pause();show(+slider.value)};
function jump(id,tick){
 const b=el(id);b.disabled=tick===null;b.onclick=()=>{pause();show(tick)};
}
function select(i){
 pause();run=runs[i];const s=run.settings;
 for(const [j,b] of [...el('routes').children].entries())b.setAttribute('aria-pressed',String(i===j));
 slider.max=run.tick;const alerts=Object.values(run.alerts);
 jump('packed',run.packed_tick);jump('alert',alerts.length?Math.min(...alerts):null);
 jump('near',run.closest.tick);jump('finish',run.tick);
 const cargo=s.cargo?'Collect '+s.cargo+(s.cargo===1?' part':' parts')+' and reach':'Reach';
 el('brief').textContent=cargo+' the exit within '+s.seconds+(s.seconds===1?' second.':' seconds.')+
 ' Filled diamonds mark pursuing guards. A touch ends the run.';
 el('insight').textContent='Closest pass in the '+run.audit.closest_sector+' sector at '+
 (run.closest.tick/run.hz).toFixed(2)+'s. '+(run.closest.clearance>0?
 'Clearance was '+run.closest.clearance.toFixed(2)+' units.':'A guard made contact.');
 el('setup').textContent='Seed '+s.seed+' \u00b7 Distance '+s.distance+' \u00b7 Sight '+s.sight+
 ' \u00b7 Runner speed '+s.runner_speed+' \u00b7 Guard speed '+s.guard_speed+' \u00b7 Tactic '+s.tactic+
 ' \u00b7 '+run.audit.verified_frames+' verified samples at '+run.hz+' Hz';
 show(0);
}
runs.forEach((r,i)=>{
 const b=document.createElement('button');
 for(const [tag,text] of [['b',r.settings.route],['span',r.status+' '],['span',(r.tick/r.hz).toFixed(2)+'s']]){
   const item=document.createElement(tag);item.textContent=text;b.append(item);
 }
 b.onclick=()=>select(i);el('routes').append(b);
});
el('download').onclick=()=>{
 const a=document.createElement('a');
 a.href=URL.createObjectURL(new Blob([JSON.stringify(run)],{type:'application/json'}));
 a.download='salvage-'+run.settings.route+'-'+run.settings.seed+'.json';a.click();
 setTimeout(()=>URL.revokeObjectURL(a.href),2000);
};
select(0);
</script></body></html>"""
