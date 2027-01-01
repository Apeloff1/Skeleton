"""Self-contained, keyboard-accessible chart for a Sky Atlas project."""
from __future__ import annotations

from base64 import b64encode
from hashlib import sha256
import json


def browser(chart: dict) -> str:
    data = json.dumps(chart, sort_keys=True, separators=(",", ":"), allow_nan=False)
    page = _PAGE.replace("CHART_JSON", data.replace("<", "\\u003c"))
    script = page.split("<script>", 1)[1].split("</script>", 1)[0]
    return page.replace("@HASH@", b64encode(sha256(script.encode()).digest()).decode())


_PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'sha256-@HASH@'; base-uri 'none'; form-action 'none'">
<title>Sky Atlas · The last crossing</title>
<style>
*{box-sizing:border-box}body{margin:0;color:#f7f6ed;background:radial-gradient(ellipse at 10% 30%,#1c4253,#0c1c30 57%,#141931);
font:17px/1.48 system-ui,sans-serif;min-height:100vh;display:grid;align-content:center}
main{width:min(1120px,94vw);margin:22px auto}header,footer{display:flex;align-items:center;justify-content:space-between;
gap:12px;flex-wrap:wrap}header{border-bottom:1px solid #628398;padding-bottom:14px}
h1,h2{font:normal clamp(32px,5vw,56px)/1.07 Georgia,serif;margin:0}h2{font-size:clamp(28px,4vw,41px);margin:.35em 0}
small,#station{font-size:12px;color:#9de0d8;font-weight:700;letter-spacing:.16em;text-transform:uppercase}
article{display:grid;grid-template-columns:1.15fr 1fr;align-items:center;gap:4%}svg{width:100%;max-height:67vh}
text{font:600 13px system-ui;fill:#def3e9;text-anchor:middle;stroke:#132c40;stroke-width:4;paint-order:stroke}
button{font:inherit;cursor:pointer;border-radius:8px;padding:11px 16px;background:#1d364b;color:#f8f4e7;border:1px solid #668895}
button:is(:hover,:focus-visible){border-color:#ffdf91;background:#2f5161}button:focus-visible{outline:3px solid #ffdf91}
#actions{display:grid;gap:10px}#actions button{text-align:left}#actions button:is(:only-child,.planned){background:#f6d490;color:#18283a}
#actions button:is(:only-child,.planned):hover{background:#ffefb4}#message{color:#ffe1a3;min-height:2.4em;margin:.7em 0}
footer{border-top:1px solid #628398;padding-top:16px;font-size:14px;color:#c1d9df}p{color:#d8e7eb}
@media(max-width:720px){article{display:block}svg{max-height:38vh}body{font-size:16px}#message{min-height:1.4em}}
</style></head><body><main><header><h1>Sky Atlas</h1><small id="seed"></small></header>
<article><svg viewBox="-245 -225 490 450" role="img" aria-label="Archipelago with journey and present position"></svg>
<section aria-live="polite"><span id="station"></span><h2 id="title"></h2><p id="story"></p>
<div id="actions"></div><p id="message" role="status"></p></section></article>
<footer><span id="log"></span><button id="restart">Return to harbor</button></footer></main>
<script>
'use strict';
const map=CHART_JSON, by=id=>document.getElementById(id), svg=document.querySelector("svg"),
      visited=new Set(), points=Object.entries(map.points), scale=181/Math.max(...points.map(([k,p])=>Math.hypot(...p)));
let voyage,i,position,errors,trail;
const label=id=>id.startsWith("island_")?"Isle "+Number(id.slice(7)):id.replaceAll("_"," ");
const xy=id=>[map.points[id][0]*scale,-map.points[id][1]*scale];
function node(tag,attrs,caption=""){
 const el=document.createElementNS("http://www.w3.org/2000/svg",tag);
 for(const [k,v] of Object.entries(attrs))el.setAttribute(k,v);
 el.textContent=caption;svg.append(el);return el;
}
function draw(next){
 svg.replaceChildren();
 for(const r of [56,112,168,206])node("circle",{cx:0,cy:0,r,fill:"none",stroke:"#426779","stroke-dasharray":"2 5"});
 node("text",{x:0,y:-210},"N");
 function line(a,b,color,w){
  const [x1,y1]=xy(a),[x2,y2]=xy(b);
  node("line",{x1,y1,x2,y2,stroke:color,"stroke-width":w,"stroke-linecap":"round"});
 }
 for(const [a,b] of map.routes)line(a,b,"#426579",1);
 for(let j=1;j<trail.length;j++)line(trail[j-1],trail[j],"#fac676",3);
 for(const [key] of points){
  const [x,y]=xy(key),at=key===position, goal=key===next&&map.aid==="guided";
  if(at||goal)node("circle",{cx:x,cy:y,r:20,stroke:at?"#ffdb8c":"#bcffc2",fill:"none","stroke-width":2});
  if(!key.startsWith("island_")&&key!==map.start&&!at&&!goal){
   node("circle",{cx:x,cy:y,r:3,fill:"#9bb4cb"});continue;
  }
  const shape="M-15 0 L-8 -8 L6 -11 L15 -2 L6 9 L-7 8 Z";
  node("path",{d:shape,transform:"translate("+x+" "+(y+6)+")",fill:"#102237"});
  node("path",{d:shape,transform:"translate("+x+" "+y+")",fill:at?"#ffce7c":goal?"#bcffc2":"#73c8bd"});
  node("text",{x,y:y>0?y+31:y-23},label(key));
 }
}
function scene(station,title,story){
 by("actions").replaceChildren();by("message").textContent="";
 by("station").textContent=station;by("title").textContent=title;by("story").textContent=story;
 updateLog();
}
function updateLog(){
 by("log").textContent=visited.size+" / "+map.voyages.length+" endings found · "+(trail.length-1)+" crossings · "+errors+" corrections";
}
function action(text,fn,planned=false){
 const b=document.createElement("button");if(planned)b.className="planned";b.textContent=text;b.onclick=fn;by("actions").append(b);
}
function start(){
 voyage=null;i=0;position=map.start;trail=[position];errors=0;draw();
 scene("Harbor keeper","Make a promise",map.intro);
 for(const v of map.voyages)action((visited.has(v.ending)?"✓  ":"")+v.promise,()=>{voyage=v;show()});
}
function show(){
 const s=voyage.steps[i];
 draw(s?.target);
 if(!s){
  visited.add(voyage.ending);
  scene("Journey complete",voyage.ending,errors===0?"Perfect navigation. Every crossing matched your chart.":"You made it across the archipelago.");
  action("Set out again",start);by("message").textContent=[...visited].join(" · ");return;
 }
 if(s.speaker){
  scene(s.speaker,label(position),s.line);
  action(s.reply,()=>{i++;show()});return;
 }
 const directions=["N","NE","E","SE","S","SW","W","NW"];
 const [x,y]=xy(position),[u,v]=xy(s.target);
 const bearing=(Math.round(Math.atan2(u-x,y-v)*4/Math.PI)+8)%8;
 const clue=map.aid==="expert"?"":(" · "+directions[bearing]+" bearing");
 scene("Crossing "+trail.length+" · "+s.mode,label(position)+" → "+label(s.target),
       s.metres+" m across the sky"+clue+". Choose the closest heading. North is at the top of your chart.");
 const offsets=map.aid==="expert"?[-2,-1,0,1,2]:[-2,0,2];
 for(const j of offsets.map(k=>(bearing+k+8)%8).sort((a,b)=>a-b)){
  action(directions[j]+(map.aid==="guided"&&j===bearing?"  ·  planned route":""),()=>{
   if(j!==bearing){errors++;updateLog();by("message").textContent="Off course. Check the chart and try again.";return}
   position=s.target;trail.push(position);i++;show();
   if(i<voyage.steps.length)by("message").textContent="Altitude "+s.altitude+" m · Stamina "+s.stamina;
  },map.aid==="guided"&&j===bearing);
 }
}
by("seed").textContent="Voyage "+map.seed+" · "+map.aid;by("restart").onclick=start;start();
</script></body></html>"""
