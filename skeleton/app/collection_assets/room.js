const toBytes=s=>Uint8Array.from(atob(s),c=>c.charCodeAt(0));
const crcTable=Uint32Array.from({length:256},(_,n)=>{
 for(let i=0;i<8;i++)n=n&1?0xedb88320^(n>>>1):n>>>1;
 return n>>>0
});
function crc(bytes){let c=0xffffffff;for(const x of bytes)c=crcTable[(c^x)&255]^(c>>>8);return(c^0xffffffff)>>>0}
function parts(ref){
 const a=ref.ids.map(id=>toBytes(parts64[id]));
 const b=new Uint8Array(ref.size);let j=0;
 for(const block of a){b.set(block,j);j+=block.length}
 if(j!==b.length||crc(b)!==ref.crc)throw Error('Package integrity check failed');
 return b
}
async function verified(ref){
 const bytes=parts(ref);
 if(globalThis.crypto?.subtle){
  const hash=new Uint8Array(await crypto.subtle.digest('SHA-256',bytes));
  const text=Array.from(hash,v=>v.toString(16).padStart(2,'0')).join('');
  if(text!==ref.sha256)throw Error('Package digest mismatch')
 }
 return bytes
}
async function getMode(id,index){
 const ref=projects[id], descriptor=ref.pages[index];
 if(typeof descriptor==='string')return unpack(descriptor);
 const [which,offset,size,raw,checksum]=descriptor;
 const project=await verified(ref.packs[which]);
 const section=project.subarray(offset,offset+size);
 const data=new Uint8Array(await new Response(new Blob([section]).stream().pipeThrough(new DecompressionStream('deflate-raw'))).arrayBuffer());
 if(data.length!==raw||crc(data)!==checksum)throw Error('Page integrity check failed');
 return new TextDecoder('utf-8',{fatal:true}).decode(data)
}
function download(blob,name){
 const link=document.createElement('a');link.download=name;
 link.href=URL.createObjectURL(blob);link.click();setTimeout(()=>URL.revokeObjectURL(link.href),30000)
}
async function saveProject(){
 const item=all[active], id=active, ix=mode, view=ticket;
 if(!item||!content)return;
 const p=projects[id].packs[item.product==='Jeeves'?ix:0];
 $('zip').disabled=true;
 try{
  const bytes=await verified(p);if(view!==ticket)return;
  download(new Blob([bytes],{type:'application/zip'}),p.name);
  $('status').textContent=item.product==='Lab'?'Extract the ZIP and import project.godot in Godot 4. Save inputs keeps the selection for a new build.':item.product==='Dragon'?'Original template saved. Use Export Map inside the editor for edits. Extract the ZIP for the Godot project.':'Extract the ZIP, then open index.html to play. The archive contains the original project.'
 }catch{if(view===ticket){$('status').textContent='Project verification failed. Re-download the full Game Room file.';$('status').setAttribute('role','alert')}}
 finally{if(view===ticket)$('zip').disabled=false}
}
function setMenu(){
 const item=all[active];
 $('zip').textContent=item?.product==='Lab'?'Starter ZIP':item?.product==='Dragon'?'Template ZIP':'Project ZIP';
 $('zip').title=item?.product==='Lab'?'Godot 4 game with the selected inputs':item?.product==='Dragon'?'Original level for browser and Godot 4':'Standalone original project';
 $('design').disabled=$('zip').disabled=!item||!content
}

const $=name=>document.getElementById(name);
const designFor=(i,j=0)=>all[i].designs[all[i].product==='Jeeves'?j:0];
function saveDesign(){
 if(active<0||!content)return;
 const name=projects[active].packs[category==='Jeeves'?mode:0].name.replace(/\.zip$/i,'-design.json');
 download(new Blob([JSON.stringify(designFor(active,mode),null,2)+'\n'],{type:'application/json'}),name);
 $('status').textContent='Open design in Skeleton Game Builder to change these settings. Dragon edits use Export Map. For custom Lab values, use Save inputs inside the challenge.';
}
function equalSettings(a,b){
 if(!a||typeof a!=='object'||Array.isArray(a)||Object.keys(a).length!==Object.keys(b).length)return false;
 return Object.keys(b).every(key=>Object.hasOwn(a,key)&&a[key]===b[key]);
}
async function findDesign(){
 const input=$('designFile'),file=input.files[0],request=ticket;input.value='';
 if(!file)return;
 try{
  if(!file.size||file.size>16384)throw Error();
  const data=JSON.parse(await file.text());
  if(ticket!==request)return;
  if(!data||data.schema!=='skeleton.creator.design.v1'||Object.keys(data).length!==3)throw Error();
  for(let id=0;id<all.length;id++){
   const row=all[id];
   const m=row.designs.findIndex(d=>d.mode===data.mode&&equalSettings(data.settings,d.settings));
   if(m===-1)continue;
   choose(row.product);await show(id,m);
   $('list').querySelector('[aria-pressed=true]')?.scrollIntoView({block:'nearest'});
   return;
  }
  $('status').textContent='This custom design is outside the collection. Use Open design in Skeleton Game Builder to build it locally.';
 }catch{
  if(ticket===request)$('status').textContent='Select a saved design JSON under 16 KiB. Open custom Mechanic Lab inputs in the desktop app.';
 }
}
$('design').onclick=saveDesign;
$('find').onclick=()=>$('designFile').click();
$('designFile').onchange=findDesign;

const fmt=s=>s.replaceAll('_',' ').replace(/\b\w/g,c=>c.toUpperCase());
const hints=new Map([
 ["Jeeves", "Collect the rune and reach the exit. Use H for a trail and U to undo. Save run keeps your progress."],
 ["Dragon", "Click to focus. Press P to pause, R to restart or T to save the playtest. Use the editor to change the map."],
 ["Stories", "Choose a story, world, campaign or maze. Rehearsal lets you edit scene timing and export it."],
 ["Lab", "Press 1, 2 or 3 to answer. The desktop lab supports custom integer inputs and game builds."],
 ["Sprites", "Use the inspector to pause, change direction and download your PNG. Collect all six lights."],
 ["3D props", "Rotate the prop and try wireframe. Save a GLB or use the complete project for physics in Godot 4."],
 ["Frontier", "Press H for a route and U to undo. Edit a campaign with Sprites and Frontier in the desktop builder."],
 ["Delve", "Use arrows or WASD. Collect numbered keys, find treasure and defeat the warden. H reveals a route, U undoes a move, M changes zoom and P replays your path."],
 ["Quest", "Choose a reply and watch your fuel and alliances. Use the editor to customize your journey."],
 ["Arcade", "Unlock stages and adjust the maps with the editor. Save custom changes inside the game."],
 ["Tides", "Steer through the gates. Watch the wind and collect rescue buoys."],
 ["Sky Atlas", "Choose a promise, then follow the chart. North is at the top. Visit the harbor to start a new route."],
]);
async function unpack(data){
 const bytes=Uint8Array.from(atob(data),ch=>ch.charCodeAt(0));
 return new Response(new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'))).json()
}
function btn(parent,label,click,on){
 const el=document.createElement('button');el.textContent=label;el.onclick=click;
 if(on!==undefined)el.setAttribute('aria-pressed',String(on));parent.append(el);return el
}
function warn(){ $('status').textContent='Could not open this page. Download the complete file and open it in a current browser.';$('status').setAttribute('role','alert') }
let all=[],active=-1,mode=0,content='',category='',matches=[],ticket=0,frame;

const favorites = new Set();
const shelfKey='skeleton-room-favorites-v1';
try {
 const old=JSON.parse(localStorage.getItem(shelfKey)||'[]');
 if(Array.isArray(old))for(const key of old.slice(0,4000))if(typeof key==='string'&&/^[a-f0-9]{64}$/.test(key))favorites.add(key)
}catch{}
let pinnedOnly=false;
const tokenAt=id=>projects[id]?.packs[0].sha256;
function updatePins(){
 $('organize').textContent='Collections · '+selectedIds().length;
 const pinned=favorites.has(tokenAt(active));
 $('star').disabled=active<0;$('star').textContent=pinned?'★ Pinned':'☆ Pin';
 $('star').setAttribute('aria-pressed',String(pinned));
 $('starOnly').setAttribute('aria-pressed',String(pinnedOnly));
 $('prev').disabled=$('next').disabled=matches.length<2;
 $('starOnly').textContent='Favorites '+all.reduce((sum,row,i)=>sum+Number(row.product===category&&favorites.has(tokenAt(i))),0)
}
$('star').onclick=()=>{
 if(active<0)return;
 const key=tokenAt(active);if(favorites.has(key))favorites.delete(key);else favorites.add(key);
 persist()
};
$('starOnly').onclick=()=>{pinnedOnly=!pinnedOnly;filter()};
for(const [key,delta] of [['next',1],['prev',-1]])$(key).onclick=()=>{
 if(matches.length<2)return;
 show(matches[(matches.indexOf(active)+delta+matches.length)%matches.length]);
 $('list').querySelector('[aria-pressed=true]')?.scrollIntoView({block:'nearest'})
};

const packDialog=$('collection');
const byDigest=new Map(projects.map((p,id)=>[p.packs[0].sha256,id]));
const selectedIds=()=>[...favorites].filter(hash=>byDigest.has(hash)).map(hash=>byDigest.get(hash));
const packName=()=>$('packTitle').value.trim()||'My arcade';
function persist(){
 let saved=true;
 try{localStorage.setItem(shelfKey,JSON.stringify([...favorites]))}catch{saved=false}
 if(pinnedOnly)filter();else updatePins();
 if(!saved)$('status').textContent='Pins are kept for this session. Choose Collections and Save pins to keep them.';
}
function collectionIds(){
 return selectedIds()
}
function tally(){
 const list=collectionIds();
 $('projectList').disabled=$('buildPack').disabled=$('recordPins').disabled=!list.length;
 const modeCount=list.reduce((sum,id)=>sum+all[id].modes.length,0);
 $('packStatus').textContent=list.length?list.length+' projects · '+modeCount+' modes · opens offline in one file.':'Pin a project first or load pins from a saved list.';
}
function renderPins(focusIndex=-1){
 const ids=selectedIds(),target=$('packRows');
 target.replaceChildren();
 const move=(i,delta)=>{
  const j=i+delta;
  if(j<0||j>=ids.length)return;
  [ids[i],ids[j]]=[ids[j],ids[i]];
  for(const id of ids)favorites.delete(tokenAt(id));
  for(const id of ids)favorites.add(tokenAt(id));
  persist();renderPins(j)
 };
 ids.forEach((id,i)=>{
  const row=document.createElement('div'),title=document.createElement('span'),group=document.createElement('small');
  group.textContent=all[id].product;title.append(group,all[id].title);row.append(title);
  for(const [symbol,label,action,disabled] of [
   ['↑','Move up',()=>move(i,-1),i===0],['↓','Move down',()=>move(i,1),i===ids.length-1],
   ['×','Unpin',()=>{favorites.delete(tokenAt(id));persist();renderPins(Math.min(i,ids.length-2))},false]
  ]){
   const b=btn(row,symbol,action);b.disabled=disabled;b.title=label;b.setAttribute('aria-label',label+' '+all[id].title)
  }
  target.append(row)
 });
 tally();
 if(focusIndex>=0)target.children[focusIndex]?.querySelector('button:enabled')?.focus()
}
$('organize').onclick=()=>{renderPins();packDialog.showModal()};
$('leavePack').onclick=()=>packDialog.close();
$('projectList').onclick=()=>{
 const entries=collectionIds().map(id=>all[id].run||designFor(id));
 if(!entries.length||entries.length>32)return;
 const title=packName();
 if(/[\u0000-\u001f\u007f-\u009f]/.test(title)){
  $('packStatus').textContent='Choose a printable collection name.';return
 }
 const data={schema:'skeleton.creator.collection.v1',title,projects:entries};
 download(new Blob([JSON.stringify(data,null,2)],{type:'application/json'}),'Skeleton-Projects.json');
 $('packStatus').textContent='Saved '+entries.length+' project inputs. Open this list with Build collection in Skeleton Game Builder.';
};
$('recordPins').onclick=()=>{
 const pins=selectedIds().map(tokenAt);
 if(pins.length)download(new Blob([JSON.stringify({schema:'skeleton.room.pins.v1',title:packName(),pins},null,2)],{type:'application/json'}),'Skeleton-pins.json')
};
$('restorePins').onclick=()=>$('pinsFile').click();
$('pinsFile').onchange=async event=>{
 const file=event.target.files[0];event.target.value='';
 if(!file)return;
 try{
  if(!file.size||file.size>320000)throw Error();
  const doc=JSON.parse(await file.text());
  if(doc?.schema!=='skeleton.room.pins.v1'||typeof doc.title!=='string'||doc.title.length>54||
   !Array.isArray(doc.pins)||!doc.pins.length||doc.pins.length>4000||
   !doc.pins.every(k=>typeof k==='string'&&/^[a-f0-9]{64}$/.test(k)))throw Error();
  const imported=new Set(doc.pins.filter(k=>byDigest.has(k)));
  if(!imported.size){$('packStatus').textContent='None of these projects appear in this library.';return}
  const previous=[...favorites];
  favorites.clear();
  for(const k of imported)favorites.add(k);
  for(const k of previous)favorites.add(k);
  $('packTitle').value=doc.title;persist();renderPins();
  $('packStatus').textContent='Loaded '+imported.size+' of '+new Set(doc.pins).size+' pinned projects. Existing pins kept.'
 }catch{$('packStatus').textContent='Open a valid Skeleton pins JSON file, up to 320 KB.'}
};
// Only static library records are packed. No document markup, input HTML or game state is copied.
const roomShell='@SHELL@';
const codeTail=document.currentScript.textContent;
const textLiteral=data=>JSON.stringify(data).replace(/[<>&\u2028\u2029]/g,c=>'\\u'+c.charCodeAt(0).toString(16).padStart(4,'0'));
$('buildPack').onclick=async()=>{
 if($('buildPack').disabled)return;
 const ids=collectionIds(),name=packName();
 if(!ids.length)return;
 const target=$('packStatus'),controls=Array.from(packDialog.querySelectorAll('button,input'));
 const old=controls.map(el=>el.disabled);controls.forEach(el=>el.disabled=true);
 const hold=e=>e.preventDefault();packDialog.addEventListener('cancel',hold);
 try{
  const table=new Map(),blocks=[],subset=[];
  for(const id of ids){
   const entry=projects[id],packs=[];
   target.textContent='Checking project '+(subset.length+1)+' of '+ids.length+'…';
   for(const project of entry.packs){
    await verified(project);
    const indices=project.ids.map(i=>{if(!table.has(i)){table.set(i,blocks.length);blocks.push(parts64[i])}return table.get(i)});
    packs.push({...project,ids:indices})
   }
   subset.push({packs,pages:entry.pages})
  }
  const raw=new Blob([JSON.stringify(ids.map(id=>all[id]))]).stream().pipeThrough(new CompressionStream('gzip'));
  const bytes=new Uint8Array(await new Response(raw).arrayBuffer());
  let encoded='';
  for(let i=0;i<bytes.length;i+=24576)encoded+=btoa(String.fromCharCode(...bytes.subarray(i,i+24576)));
  const start=codeTail.indexOf('\nconst toBytes=');
  if(start<0)throw Error();
  const output=new Blob([toBytes(roomShell),'const inventory=',textLiteral(encoded),',parts64=',textLiteral(blocks),',projects=',textLiteral(subset),',roomName=',textLiteral(name),';',codeTail.slice(start),'<'+ '/script></body></html>'],{type:'text/html;charset=utf-8'});
  download(output,'Skeleton-Collection.html');
  target.textContent='Saved '+ids.length+' projects. Open Skeleton-Collection.html in your browser.'
 }catch{target.textContent='Could not check and pack these files. Try the full library in an up-to-date browser.'}
 finally{controls.forEach((el,i)=>el.disabled=old[i]);packDialog.removeEventListener('cancel',hold)}
};
if(roomName){
 document.title=roomName+' · Skeleton';
 document.querySelector('header strong').textContent=roomName;
 $('packTitle').value=roomName
}

// Only explicit stopwatch measurements leave this tab, via Save times.
// Isolate each activity even if it shares a ZIP with another activity.
const trials=new Map();
let started=null,tick;
function currentTrials(){
 if(!content)return null;
 const digest=projects[active].packs[category==='Jeeves'?mode:0].sha256,key=digest+'/'+mode;
 if(!trials.has(key))trials.set(key,{schema:'skeleton.room.times.v1',project_sha256:digest,activity:mode,target_ms:60000,times_ms:[]});
 return trials.get(key)
}
function renderTimes(message=''){
 const row=currentTrials(),times=row?.times_ms||[],count=times.length,running=started!==null;
 $('timeRun').disabled=!row||count>=256;
 $('timeRun').textContent=running?'Finish run':'Start timer';
 $('cancelTime').disabled=!running;
 $('targetTime').disabled=!row||running;
 $('saveTimes').disabled=$('undoTime').disabled=running||!count;
 const summary=count?count+' / 256 recorded · Last '+(times[count-1]/1000)+' s · '+times.filter(ms=>ms<=row.target_ms).length+' within target.':row?'No runs yet.':'Choose a project.';
 $('timeStats').textContent=message||summary
}
function stopClock(){
 clearInterval(tick);started=null;$('elapsed').textContent=''
}
function selectTrials(){
 stopClock();
 $('targetTime').value=(currentTrials()?.target_ms||60000)/1000;
 renderTimes()
}
function setTarget(){
 const row=currentTrials(),input=$('targetTime');
 if(!row||!input.reportValidity())return false;
 row.target_ms=Math.round(input.valueAsNumber*1000);
 renderTimes();return true
}
$('targetTime').onchange=setTarget;
$('timeRun').onclick=()=>{
 const row=currentTrials();
 if(!row||row.times_ms.length>=256)return;
 if(started===null){
  if(!setTarget())return;
  started=performance.now();
  tick=setInterval(()=>{$('elapsed').textContent=' · '+((performance.now()-started)/1000).toFixed(1)+' s'},200);
  renderTimes('Timing this run. Finish when you reach your goal.');frame.focus()
 }else{
  const ms=Math.round(performance.now()-started);stopClock();
  if(ms<1||ms>86400000){renderTimes('Run discarded. Time a task between 1 ms and 24 hours.');return}
  row.times_ms.push(ms);renderTimes()
 }
};
$('cancelTime').onclick=()=>{stopClock();renderTimes()};
document.addEventListener('visibilitychange',()=>{
 if(document.hidden&&started!==null){stopClock();renderTimes('Timer cancelled because the page was hidden.')}
});
$('undoTime').onclick=()=>{currentTrials().times_ms.pop();renderTimes()};
$('saveTimes').onclick=()=>{
 if(!setTarget())return;
 const row=currentTrials();
 download(new Blob([JSON.stringify(row,null,2)+'\n'],{type:'application/json'}),'Playtest-'+row.project_sha256.slice(0,12)+'-'+mode+'.json')
};

async function show(id,index=0){
 const request=++ticket;active=id;mode=index;content='';selectTrials();
 const item=all[id];updatePins();setMenu();$('save').disabled=$('restart').disabled=$('full').disabled=true;
 $('modes').replaceChildren();$('stage').replaceChildren();$('status').setAttribute('role','status');
 for(const el of $('list').children)el.setAttribute('aria-pressed',String(Number(el.dataset.id)===id));
 if(!item){$('title').textContent='No matches';$('tip').textContent=pinnedOnly?'Turn off Favorites to see all projects. Use Pin to mark your favorites.':'Clear a filter or try another search.';$('status').textContent='';return}
 $('title').textContent=item.title;$('tip').textContent=item.note;
 item.modes.forEach((name,j)=>btn($('modes'),name,()=>{if(j!==mode)show(id,j)},index===j));
 $('status').textContent='Opening the local game…';
 try{
  const selected=await getMode(id,index);
  if(ticket!==request)return;
  if(!selected)throw Error();
  content=selected;setMenu();selectTrials();
  frame=document.createElement('iframe');frame.title=item.title+' • '+item.modes[index];
  frame.setAttribute('sandbox','allow-scripts allow-downloads');
  frame.srcdoc=content;$('stage').append(frame);
  $('save').disabled=$('restart').disabled=$('full').disabled=false;
  $('status').textContent=item.modes[index]==='Routes'?'These are witness routes for the campaign challenge. The story uses separate checkpoints.':item.modes[index]==='Level editor'?'Edit the map and export the changes inside the editor. Save HTML keeps the original editor.':(hints.get(category)||'Open the project to see its controls.');
 }catch{if(ticket===request)warn()}
}
function filter(){
 const q=$('search').value.trim().toLowerCase().replaceAll('_',' '),options=[...$('filters').querySelectorAll('select')];
 matches=all.map((v,i)=>i).filter(i=>{const a=all[i];return a.product===category&&(!pinnedOnly||favorites.has(tokenAt(i)))&&options.every(s=>!s.value||a.filters[s.name]===s.value)&&(!q||[a.title,a.note,...Object.values(a.filters)].join(' ').replaceAll('_',' ').toLowerCase().includes(q))});
 $('list').replaceChildren();$('list').scrollTop=0;$('count').textContent=matches.length+(category==='Lab'?(matches.length===1?' family':' families'):(matches.length===1?' project':' projects'));
 $('pick').disabled=!matches.length;
 for(const id of matches){
  const item=all[id],b=btn($('list'),item.title,()=>{if(active!==id)show(id)},active===id);b.dataset.id=id;
  const meta=document.createElement('small');meta.textContent=Object.values(item.filters).map(fmt).join(' · ');b.append(meta)
 }
 updatePins();if(!matches.includes(active))show(matches[0]??-1)
}
function choose(group){
 pinnedOnly=false;category=group;document.body.className=group.toLowerCase();$('search').value='';$('filters').replaceChildren();
 $('section').textContent=group==='Jeeves'?'Expeditions':group==='Dragon'?'Arcade':group==='Lab'?'Mechanic Lab':group==='Stories'?'Story library':group;
 for(const tab of $('tabs').children)tab.setAttribute('aria-pressed',String(tab.dataset.group===group));
 const items=all.filter(x=>x.product===group);
 for(const key of Object.keys(items[0].filters)){
  const label=document.createElement('label');label.textContent=fmt(key);
  const select=document.createElement('select');select.name=key;select.add(new Option('Any',''));
  for(const v of [...new Set(items.map(t=>t.filters[key]))].sort((a,b)=>a.localeCompare(b,'en',{numeric:true})))select.add(new Option(fmt(v),v));
  select.onchange=filter;label.append(select);$('filters').append(label)
 }
 filter()
}
async function start(){
 all=await unpack(inventory);if(!all.length||all.length!==projects.length)throw Error();
 // Include every reviewed project even when it has no workshop-specific hint.
 const products=new Set([...hints.keys(),...all.map(row=>row.product)]);
 for(const group of products){
  if(!all.some(row=>row.product===group))continue;
  const b=btn($('tabs'),group,()=>{if(group!==category)choose(group)},false);
  b.dataset.group=group;const count=document.createElement('span');count.textContent=all.filter(i=>i.product===group).length;b.append(count)
 }
 $('zip').onclick=saveProject;
 $('reset').onclick=()=>choose(category);$('search').oninput=filter;
 $('pick').onclick=()=>{const pool=matches.filter(i=>i!==active);if(pool.length){show(pool[Math.floor(Math.random()*pool.length)]);$('list').querySelector('[aria-pressed=true]')?.scrollIntoView({block:'nearest'})}};
 $('restart').onclick=()=>show(active,mode);
 $('full').hidden=!document.fullscreenEnabled;
 $('full').onclick=async()=>{try{await $('stage').requestFullscreen();frame.focus()}catch{$('status').textContent='Full screen is unavailable. Save the game to open it separately.'}};
 $('save').onclick=()=>{
  if(!content)return;
  const link=document.createElement('a');link.download=(all[active].title+'-'+all[active].modes[mode]).replace(/[^a-zA-Z0-9-]+/g,'-')+'.html';
  link.href=URL.createObjectURL(new Blob([content],{type:'text/html;charset=utf-8'}));link.click();setTimeout(()=>URL.revokeObjectURL(link.href),30000)
 };
 let requested='';try{requested=decodeURIComponent(location.hash.slice(1))}catch{}
 choose(all.find(row=>row.product.toLowerCase()===requested.toLowerCase())?.product||all[0].product)
}
start().catch(warn);
