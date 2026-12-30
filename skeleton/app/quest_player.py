"""Portable illustrated player and text editor for a fixed, compiled Quest design."""
from __future__ import annotations

from base64 import b64encode
from hashlib import sha256
import json


_PAGE = """<!doctype html>
<html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none';script-src 'sha256-@HASH@';style-src 'unsafe-inline';base-uri 'none';form-action 'none';object-src 'none'">
<title>Lanternwake</title>
<style>
:root{color-scheme:dark;--accent:#ffd784;--muted:#bbc0db;--edge:#393b57}
*{box-sizing:border-box}
body{margin:0;background:radial-gradient(ellipse at top,#252644,#101124 65%);min-height:100vh;color:#fff5e4;font:16px/1.48 system-ui,sans-serif}
main{max-width:1090px;margin:auto;padding:clamp(10px,2vw,24px)}
h1,h2,h3,p{margin:0;overflow-wrap:anywhere}
h1,h2{font:normal clamp(26px,3.4vw,39px)/1.1 Georgia,serif;letter-spacing:-.025em}
h2{font-size:clamp(24px,3vw,34px)}
header,nav,.bar{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}
header{margin-bottom:15px}
small,.mark{font:bold 12px/1.35 ui-monospace,monospace;text-transform:uppercase;letter-spacing:.09em;color:var(--accent)}
header small{display:block;margin-bottom:4px}
button,select,input,textarea{background:#22243e;color:inherit;font:inherit;border:1px solid #474968;border-radius:9px;padding:9px 12px;min-width:0}
button{cursor:pointer;font-size:14px;font-weight:600;touch-action:manipulation}
button:disabled{opacity:.4;cursor:default}
button:enabled:hover{border-color:var(--accent);color:var(--accent)}
:focus-visible{outline:3px solid var(--accent);outline-offset:3px}
article{display:grid;grid-template-columns:minmax(0,1.08fr) minmax(0,1fr);gap:16px;align-items:start}
section,details,dialog{background:#191b32;border:1px solid var(--edge);border-radius:15px;overflow:hidden}
section{min-width:0}
canvas{display:block;width:100%;height:auto;image-rendering:pixelated}
#scene,.inset{padding:clamp(13px,2vw,22px);display:grid;gap:13px}
#bars{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px}
#bars span{display:block;font-size:14px;color:var(--muted)}
#bars b{display:block;font:600 24px/1.3 ui-monospace,monospace}
#bars progress{display:block;width:100%;height:7px;accent-color:var(--accent)}
#last,#meta,#goal,#help,#notice,.endnote{color:var(--muted);font-size:14px}
#last{color:var(--accent);font-style:italic}
#question{font:normal clamp(19px,2.5vw,23px)/1.36 Georgia,serif}
#answers{display:grid;gap:9px}
#answers button{display:grid;grid-template-columns:31px 1fr;gap:2px 10px;text-align:left;overflow-wrap:anywhere;padding:13px}
#answers i{font:600 16px/30px monospace;color:#191729;border-radius:8px;background:var(--accent);text-align:center;grid-row:1/3;align-self:center}
#answers span{font-size:13px;font-weight:500;color:var(--muted)}
#answers strong{font-size:16px}
#points{font-weight:bold;color:var(--accent)}
#score{font-weight:bold;font-size:21px}
#log{margin-top:14px;padding:12px 17px}
#log div{display:grid;gap:8px;margin-top:8px}
#log button{text-align:left;overflow-wrap:anywhere}
summary{cursor:pointer;color:var(--accent);font-weight:600;font-size:14px}
#notice{min-height:22px;margin:7px 0}
dialog{width:min(560px,96vw);max-width:96vw;max-height:94dvh;overflow:auto;padding:18px;color:inherit}
dialog::backdrop{background:#080a18d9}
label{display:grid;gap:4px;font-size:14px;color:var(--muted);margin:10px 0}
label>*{color:#fff5e4;width:100%}
textarea{resize:vertical}
[hidden]{display:none!important}
#apply,#write{background:var(--accent);color:#13172e;border-color:transparent}
#apply:hover,#write:hover{background:white}
@media(max-width:710px){
 article{grid-template-columns:1fr;gap:12px}
 canvas{height:clamp(120px,38vw,225px);object-fit:cover}
 .inset,#scene{gap:9px}
 #bars b{font-size:20px}
 header{margin-bottom:10px}
 nav{gap:6px}
 button{font-size:13px;padding:8px}
}
</style></head><body>
<main>
<header><div><small>Jeeves &nbsp; / &nbsp; Quest</small><h1 id="title"></h1></div>
<nav><button id="write">Edit script</button><button id="save">Save story</button>
<button id="open">Open story</button><input id="file" type="file" hidden accept=".json">
<button id="export">Export HTML</button></nav></header>
<article>
<section><canvas id="sky" width="432" height="218" aria-label="Airship above the floating city" role="img"></canvas>
<div class="inset"><div class="bar"><small id="city"></small><span id="points"></span></div>
<div id="bars"></div><p id="meta"></p><p id="goal"></p></div></section>
<section id="scene"><div class="bar"><small id="chapter"></small><small id="clock"></small></div>
<p id="last"></p><h2 id="location"></h2><div id="speaker" class="mark"></div>
<div aria-live="polite"><p id="question"></p><p id="score"></p></div>
<div id="answers"></div><p id="help">Choose 1 or 2. At 16 trust an ally adds one fuel. Each fuel shortfall costs 10 points.</p>
<div class="bar"><button id="undo">Undo · U</button><button id="guide" aria-pressed="false">Hints</button>
<button id="reset">Restart · R</button></div></section>
</article><p id="notice" role="status"></p>
<details id="log"><summary>Ship's log · revisit a choice</summary><div id="history"></div></details>
</main>
<dialog id="editor" aria-labelledby="editHeading">
<div class="bar"><h2 id="editHeading">Write your story</h2><button id="cancel">Cancel</button></div>
<p class="endnote">Rewrite the dialogue or endings. The choices keep their original effects. Apply edits, then use Save story or Export HTML.</p>
<label>Story title<input id="book" maxlength="60" required></label>
<label>Page<select id="page"></select></label><div id="fields"></div>
<div class="bar"><button id="original">Reset page</button><button id="apply">Apply changes</button></div>
<p id="validation" role="status"></p></dialog>
<script id="story" type="application/json">@GAME@</script>
<script>@SCRIPT@</script></body></html>"""

_SCRIPT = r"""'use strict';
const $=id=>document.getElementById(id);
const raw=$('story').textContent, original=JSON.parse(raw), game=original.template;
const pageSource='<!doctype html>\n'+document.documentElement.outerHTML;
const set=(id,text)=>$(id).textContent=text;
const make=(tag,text)=>{const el=document.createElement(tag);el.textContent=text;return el};
const names={rue:'Rue',ivo:'Ivo',fuel:'Fuel'};
const defaults={title:game.title};
const pages=[];
game.chapters.forEach((c,i)=>{
 const fields=[[c.id,'Chapter title',70,c.name],[c.id+'-line','Dialogue · '+c.speaker,270,c.line]];
 c.answers.forEach((a,k)=>{
  fields.push([c.id+k,'Answer '+(k+1),85,a.label],[c.id+k+'-result','Consequence '+(k+1),170,a.result])
 });
 pages.push({fields,name:'Chapter '+(i+1)+' · '+c.name});
});
for(const [key,ending] of Object.entries(game.endings)){
 pages.push({name:'Ending · '+ending.name,fields:[[key,'Ending title',70,ending.name],[key+'-line','Epilogue',270,ending.line]]})
}
const limits={title:60};
for(const p of pages)for(const [key,label,max,value] of p.fields){defaults[key]=value;limits[key]=max}
let words=original.words||{...defaults}, path=[], hints=false, draft, request=0;
document.documentElement.style.setProperty('--accent',game.colors[4]);

function paint(index,done){
 const canvas=$('sky'),c=canvas.getContext('2d'),w=432,h=218;
 let seed=Number(game.settings.seed)+41;
 const rnd=()=>(seed=Math.imul(1664525,seed)+1013904223>>>0)/4294967296;
 const box=(x,y,a,b,col)=>{c.fillStyle=col;c.fillRect(Math.floor(x),Math.floor(y),a,b)};
 const poly=(points,color)=>{
  c.fillStyle=color;c.beginPath();
  for(const [x,y] of points)c.lineTo(Math.round(x),Math.round(y));
  c.closePath();c.fill()
 };
 const disk=(x,y,r,color)=>{
  c.fillStyle=color;c.beginPath();c.arc(x,y,r,0,Math.PI*2);c.fill()
 };
 const [night,mid,sun,rock,accent]=game.colors;
 const progress=index/game.chapters.length;
 const gradient=c.createLinearGradient(0,0,0,h);
 gradient.addColorStop(0,night);gradient.addColorStop(.49,mid);gradient.addColorStop(.85,sun);gradient.addColorStop(1,rock);
 box(0,0,w,h,gradient);
 for(let i=0;i<87;i++)box(rnd()*w,rnd()*91,1,1,'#ffeaccaf');
 const sx=305-110*progress,sy=54+70*progress;
 disk(sx,sy,43,'#fff0aa18');disk(sx,sy,35,'#fff4b825');disk(sx,sy,29,'#fff3bf');
 for(let j=0;j<29;j++){
  const y=38+rnd()*128,x=((rnd()*540-index*6+540)%540)-64;
  for(let k=0;k<5;k++)box(x+rnd()*30,y-rnd()*6,13+Math.floor(rnd()*45),1+Math.floor(rnd()*4),'#fff1df24')
 }
 for(let j=0;j<2;j++){
  c.globalAlpha=.33+.31*j;
  for(let i=-60;i<w+60;i+=35){
   const x=i-22*j,y=86+rnd()*68+24*j;
   poly([[x-54,h],[x-19,y+33],[x,y],[x+10,y+18],[x+21,y+24],[x+81,h]],rock);
   if(game.settings.realm==='glacier')poly([[x-8,y+14],[x,y],[x+13,y+18],[x-3,y+9]],'#fff3ff');
   if(game.settings.realm==='volcano')box(x-3,y+2,8,4,'#ff8664')
  }
 }
 c.globalAlpha=1;
 const island=(x,y,s)=>{
  c.save();c.translate(x,y);c.scale(s,s);
  poly([[-87,0],[-43,34],[-29,29],[-5,59],[13,31],[26,36],[74,0]],rock);
  poly([[-87,0],[-5,59],[-24,14],[74,0]],'#101228');
  box(-86,-2,162,4,'#d28055');
  for(let k=-74;k<62;k+=13){
   const t=8+Math.floor(rnd()*28);
   box(k,-t,14,t,rock);box(k,-t,3,t,'#191b33');
   poly([[k-2,-t],[k+7,-t-7],[k+15,-t]],'#1d1933');
   for(let z=5;z<t;z+=6)for(let b=4;b<14;b+=4)if(rnd()>.37)box(k+b,-z,2,3,sun);
   if(game.settings.realm==='orchard')disk(k,-2,6,'#82604e')
  }
  box(4,-68,12,68,'#201a32');box(1,-63,18,9,sun);
  poly([[-2,-63],[10,-79],[22,-63]],rock);
  box(9,-88,1,12,rock);box(10,-88,12,4,accent);
  for(const b of [-53,-29,36])box(b,10,2,24+rnd()*24,'#fef3dc94');
  c.restore()
 };
 island(73,155,.52);island(360,130,.42);island(249,148,.94);
 const x=77+158*progress,y=65-12*Math.sin(Math.PI*progress);
 c.save();c.translate(x,y);
 for(let i=-16;i<=16;i+=8)box(i,0,1,29,rock);
 poly([[-52,-14],[-33,-7],[-50,-1]],rock);poly([[-49,10],[-34,2],[-49,-3]],rock);
 c.fillStyle='#2c203a';c.beginPath();c.ellipse(0,0,42,18,0,0,Math.PI*2);c.fill();
 for(let i=-32;i<=32;i+=8){
  const t=Math.floor(15*Math.sqrt(1-i*i/1400));box(i-3,-t,7,t+1,i%16===0?accent:sun);box(i-3,0,7,t,'#a85e51')
 }
 box(-31,3,64,3,rock);box(-14,21,23,9,rock);
 for(let b=-11;b<9;b+=5)box(b,23,3,3,sun);
 poly([[-25,27],[-16,36],[13,36],[26,25]],'#1c1931');box(-23,27,45,2,accent);
 disk(18,23,4,'#ffef9a');disk(18,23,9,'#ffd38340');c.restore();
 if(done)for(let i=0;i<80;i++)box(rnd()*w,rnd()*h,2,2,accent);
}

function summarize(){
 const s={...game.start,rescues:0,ending:'',tokens:[],entries:[]};
 for(const [i,j] of path.entries()){
  const chapter=game.chapters[i],a=chapter.answers[j],old=s[a.ally];
  s[a.ally]+=a.trust;
  s.fuel+=a.fuel;
  let effect=words[chapter.id+j+'-result'];
  if(old<16&&s[a.ally]>=16){s.fuel++;effect+=' '+names[a.ally]+' shares a fuel flask.'}
  if(s.fuel<0){s.rescues-=s.fuel;s.fuel=0;effect+=' The tug crew tows you clear.'}
  s.tokens.push('choice:'+chapter.id+':'+a.id);
  s.entries.push({label:words[chapter.id+j],effect})
 }
 if(path.length===game.chapters.length)s.ending=game.routes.find(e=>e.requires.every(x=>s.tokens.includes(x))).id;
 s.score=Math.max(0,40+s.rue+s.ivo+3*s.fuel-10*s.rescues+(s.ending===game.settings.objective?25:0));
 return s
}
function pick(n){
 if(n!==0&&n!==1||path.length>=game.chapters.length)return;
 path.push(n);render()
}
function undo(){if(path.length){path.pop();render()}}
function render(){
 request++;
 const s=summarize(),i=path.length,c=game.chapters[i],end=s.ending,target=game.settings.objective;
 set('notice','');document.title=words.title;set('title',words.title);set('city',game.city);
 paint(i,!!end);
 set('meta',game.role+' · '+game.cargo+' · '+game.settings.difficulty+' · Seed '+game.settings.seed);
 set('points',s.score+' points');
 $('bars').replaceChildren();
 for(const [id,name] of Object.entries(names)){
  const col=make('div',''),m=document.createElement('progress');
  m.max=id==='fuel'?20:40;m.value=s[id];m.setAttribute('aria-label',name);
  col.append(make('span',name),make('b',s[id]),m);$('bars').append(col)
 }
 const mission=target==='free'?'Explore all four endings.':'Aim for '+words[target]+' to earn 25 bonus points.';
 set('goal',mission+' Fuel shortfalls · '+s.rescues);
 set('chapter',end?'Epilogue':'Chapter '+(i+1)+' / '+game.chapters.length);
 set('clock',String(16+Math.floor(i/2)).padStart(2,'0')+(i%2?':30':':00'));
 set('last',s.entries.at(-1)?.effect||'');$('last').hidden=!i;
 set('location',words[end||c.id]);set('speaker',end?'The city remembers':c.speaker+(c.speaker==='Rue'?' · Chief pilot':' · Gardener'));
 set('question',words[(end||c.id)+'-line']);
 set('score',end?'Final score · '+s.score:'');
 const answers=$('answers');answers.replaceChildren();
 if(!end)c.answers.forEach((a,j)=>{
  const b=make('button','');b.dataset.answer=String(j);
  b.append(make('i',j+1),make('strong',words[c.id+j]),make('span',
   names[a.ally]+' +'+a.trust+' · Fuel '+(a.fuel>=0?'+':'')+a.fuel+(a.trained?' · Skilled':'')));
  b.onclick=()=>pick(j);answers.append(b)
 });
 else{
  const leader=s.rue===s.ivo?'Rue and Ivo agree to share the helm.':s.rue>s.ivo?'Rue draws a new map in your honor.':'Ivo names the first orchard after you.';
  answers.append(make('p',leader));
  if(target!=='free')answers.append(make('p',target===end?'Target achieved · +25 points':'Your target was '+words[target]+'.'));
  const again=make('button','Try another ending');again.onclick=undo;answers.append(again)
 }
 $('guide').setAttribute('aria-pressed',String(hints));
 set('help',hints?'Tether docks or trees first. Anchor for '+words.harbor+' or '+words.gardens+', or fly on for '+words.fleet+' or '+words.beacon+'. Your role gives +4 trust and +1 fuel on skilled choices.':
  'Choose 1 or 2. At 16 trust an ally adds one fuel. Each fuel shortfall costs 10 points.');
 $('undo').disabled=!i;
 const log=$('history');log.replaceChildren();
 if(!i)log.append(make('span','Your decisions will appear here.'));
 s.entries.forEach((entry,j)=>{
  const b=make('button',(j+1)+' · '+entry.label+' — '+entry.effect);
  b.onclick=()=>{path=path.slice(0,j);render();$('log').open=false;$('location').scrollIntoView({block:'nearest'})};
  log.append(b)
 })
}
$('undo').onclick=undo;
$('reset').onclick=()=>{path=[];render()};
$('guide').onclick=()=>{hints=!hints;render()};
document.addEventListener('keydown',event=>{
 if($('editor').open||event.altKey||event.ctrlKey||event.metaKey||event.repeat)return;
 const k=event.key.toLowerCase();
 if(k==='1'||k==='2')pick(Number(k)-1);
 if(k==='u')undo();
 if(k==='r')$('reset').click()
});
function valid(v){
 return v&&typeof v==='object'&&!Array.isArray(v)&&Object.keys(v).length===Object.keys(limits).length&&
  Object.entries(limits).every(([k,n])=>Object.hasOwn(v,k)&&typeof v[k]==='string'&&v[k].trim()&&v[k].length<=n&&!/[\u0000-\u001f\u007f\u202a-\u202e\u2066-\u2069]/.test(v[k]))
}
function editPage(){
 const p=pages[Number($('page').value)];
 $('fields').replaceChildren();
 for(const [k,label,max] of p.fields){
  const l=make('label',label),box=make(max>100?'textarea':'input','');
  box.value=draft[k];box.maxLength=max;box.required=true;box.dataset.field=k;
  box.oninput=()=>draft[k]=box.value;l.append(box);$('fields').append(l)
 }
}
$('write').onclick=()=>{
 draft={...words};$('book').value=draft.title;
 $('page').replaceChildren(...pages.map((p,i)=>new Option(p.name,i)));
 $('page').value=String(path.length<game.chapters.length?path.length:game.chapters.length+Object.keys(game.endings).indexOf(summarize().ending));
 set('validation','');editPage();$('editor').showModal()
};
$('book').oninput=()=>draft.title=$('book').value;
$('page').onchange=editPage;
$('original').onclick=()=>{for(const [k] of pages[Number($('page').value)].fields)draft[k]=defaults[k];editPage()};
$('cancel').onclick=()=>$('editor').close();
$('apply').onclick=()=>{
 if(!valid(draft)){
  const i=pages.findIndex(p=>p.fields.some(([k])=>!draft[k].trim()||/[\u0000-\u001f\u007f\u202a-\u202e\u2066-\u2069]/.test(draft[k])));
  if(i!==-1){$('page').value=String(i);editPage()}
  set('validation','Give every field a short, single line of text.');return
 }
 words=draft;$('editor').close();render();set('notice','Changes applied. Save your story to keep them.')
};
function download(name,contents,type){
 const a=make('a','');a.download=name;
 a.href=URL.createObjectURL(new Blob([contents],{type}));a.click();
 setTimeout(()=>URL.revokeObjectURL(a.href),30000)
}
$('save').onclick=()=>download('Lanternwake-story.json',JSON.stringify({schema:'skeleton.quest.story.v1',source:game.source,path,words}), 'application/json');
$('export').onclick=()=>{
 const clean=JSON.stringify({template:game,words}).replace(/[<>&\u2028\u2029]/g,c=>'\\u'+c.charCodeAt(0).toString(16).padStart(4,'0'));
 const page=pageSource.replace(raw,()=>clean);
 download('Lanternwake.html',page,'text/html;charset=utf-8')
};
$('open').onclick=()=>$('file').click();
$('file').onchange=async event=>{
 const f=event.target.files[0],ticket=++request;event.target.value='';
 if(!f)return;
 try{
  if(f.size<1||f.size>65536)throw Error();
  const data=JSON.parse(await f.text());
  if(ticket!==request||$('editor').open)return;
  if(data?.schema!=='skeleton.quest.story.v1'||data.source!==game.source||Object.keys(data).length!==4||
   !Array.isArray(data.path)||data.path.length>game.chapters.length||!data.path.every(i=>i===0||i===1)||!valid(data.words))throw Error();
  words=data.words;path=data.path;render();set('notice','Story restored. The score was rebuilt from your choices.')
 }catch{if(ticket===request)set('notice','Choose a valid saved story from this template. Your current story is unchanged.')}
};
render();"""


def browser(game: dict) -> bytes:
    pin = b64encode(sha256(_SCRIPT.encode()).digest()).decode()
    data = json.dumps({"template": game}, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return _PAGE.replace("@HASH@", pin).replace("@SCRIPT@", _SCRIPT).replace(
        "@GAME@", data.replace("<", r"\u003c")).encode()
