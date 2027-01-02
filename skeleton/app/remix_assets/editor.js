'use strict';
function installRemix({templates,palettes,game:base,fields,art,template,reserve}){
 const $=id=>document.getElementById(id);
 const select=$('rmChapter'),board=$('rmBoard'),status=$('rmStatus'),preview=$('rmPreview');
 function btn(parent,label,handler){
  const button=document.createElement('button');
  button.textContent=label;button.onclick=handler;parent.append(button);
  return button
 }
 function download(blob,name){
  const link=document.createElement('a'),url=URL.createObjectURL(blob);
  link.href=url;link.download=name;document.body.append(link);link.click();link.remove();
  setTimeout(()=>URL.revokeObjectURL(url),30000)
 }
 function offer(id,values){
  $(id).replaceChildren(...values.map(v=>new Option(v.charAt(0).toUpperCase()+v.slice(1),v)))
 }
 const format='skeleton.room.remix.v1', clone=x=>structuredClone(x);
 const brushNames=['Land','Water','Storm','Start','Beacon','Gate','Gem 1','Gem 2','Gem 3'];
 const icons={Land:'',Water:'≈',Storm:'▲',Start:'S',Beacon:'★',Gate:'⚑',Gem:'◆'};
 let state,history=[],brush='Land',which=0,serial=0,portraitTick=0;
 offer('rmSkin',Object.keys(art.skins));
 offer('rmColors',Object.keys(palettes));offer('rmFuel',['0','3','6','10','15','20','30','50']);
 $('rmHero').textContent=art.title;
 $('rmDetails').textContent=fields.speed+' fps · '+fields.scale+'× pixels · '+fields.padding+' px gutter';
 function hero(){
  return {title:art.title,frames:art.frames,animations:art.animations,png:art.skins[state.hero.palette]}
 }
 async function paintHero(){
  const ticket=++portraitTick;
  try{
   const data=hero(),img=new Image();img.src='data:image/png;base64,'+data.png;await img.decode();
   if(ticket!==portraitTick)return;
   const ctx=$('rmPortrait').getContext('2d');ctx.imageSmoothingEnabled=false;
   ctx.clearRect(0,0,64,64);ctx.drawImage(img,...data.frames[data.animations.idle[0]][0],0,0,64,64)
  }catch{if(ticket===portraitTick)status.textContent='Choose a different costume.'}
 }
 const edit=c=>({tiles:c.tiles.slice(),storms:c.storms.slice(),coins:c.coins.slice(),signal:c.signal,start:c.route[0],gate:c.route.at(-1),objective:c.objective});
 function begin(doc){
  history=[];which=base.start;
  state=doc||{schema:format,template,title:base.title,hero:clone(fields),
      palette:base.settings.palette,reserve,charts:base.chapters.map(edit)};
  select.replaceChildren(...base.chapters.map((_,i)=>new Option('Chart '+(i+1)+(i===base.start?' · Start':''),i)));
  select.value=String(which);$('rmTitle').value=state.title;
  $('rmSkin').value=state.hero.palette;
  $('rmColors').value=state.palette;$('rmFuel').value=String(state.reserve);
  paintHero();selectBrush('Land');redraw()
 }
 function neighbors(i){
  const w=base.width,h=base.height;
  return [i+1,i-w,i+w,i-1].filter(v=>v>=0&&v<w*h&&Math.abs(v%w-i%w)<=1)
 }
 // Weighted shortest route, with separate search before and after collecting the signal.
 function leg(c,start,end){
  const costs=Array(c.tiles.length).fill(Infinity),previous=[],pending=new Set([start]);
  costs[start]=0;
  while(pending.size){
   let i;
   for(const n of pending)if(i===undefined||costs[n]<costs[i])i=n;
   pending.delete(i);
   if(i===end)break;
   for(const n of neighbors(i)){
    if(c.tiles[n]===2)continue;
    const cost=costs[i]+(c.storms.includes(n)?3:1);
    if(cost<costs[n]){previous[n]=i;costs[n]=cost;pending.add(n)}
   }
  }
  if(!isFinite(costs[end]))return null;
  const points=[end];while(points[0]!==start)points.unshift(previous[points[0]]);
  return {points,cost:costs[end]}
 }
 function route(c){
  const a=leg(c,c.start,c.signal),b=leg(c,c.signal,c.gate);
  if(!a||!b)return null;
  const points=a.points.concat(b.points.slice(1));
  const reachable=new Set([c.start]);
  for(const i of reachable)for(const n of neighbors(i))if(c.tiles[n]!==2)reachable.add(n);
  return {points,cost:a.cost+b.cost,missing:c.coins.filter(i=>!reachable.has(i)).length}
 }
 function selectBrush(b){
  brush=b;[...$('rmTools').children].forEach((el,i)=>el.setAttribute('aria-pressed',String(brushNames[i]===b)))
 }
 function feature(c,i){
  if(i===c.start)return 'Start';if(i===c.gate)return 'Gate';if(i===c.signal)return 'Beacon';
  if(c.coins.includes(i))return 'Gem';if(c.storms.includes(i))return 'Storm';return c.tiles[i]===2?'Water':'Land'
 }
 function touch(message=''){
  ++serial;status.textContent=message;preview.replaceChildren()
 }
 function redraw(focus){
  touch();
  const c=state.charts[which],colors=palettes[state.palette],r=route(c);
  $('rmStory').value=c.objective;$('rmUndo').disabled=!history.length;
  const links=base.chapters[which].exits;
  $('rmBranches').textContent=links.length?'Next chart  ·  '+links.map(n=>n+1).join(' or '):'Final chart  ·  Reach the gate to finish.';
  board.style.gridTemplateColumns='repeat('+base.width+',minmax(0,1fr))';
  board.replaceChildren();
  let cursor=focus??c.start;
  c.tiles.forEach((v,i)=>{
   const f=feature(c,i),b=btn(board,icons[f],()=>paint(i));
   b.style.background=v===2?colors[0]:colors[(i%base.width+Math.floor(i/base.width))%2?1:2];
   b.dataset.feature=f;b.dataset.route=String(f==='Land'&&Boolean(r?.points.includes(i)));
   b.setAttribute('aria-label',(f==='Gem'?'Gem '+(c.coins.indexOf(i)+1):f)+' at '+(i%base.width+1)+', '+(Math.floor(i/base.width)+1));
   b.title=b.getAttribute('aria-label');
   // A chart occupies one tab stop, even on the largest map.
   b.tabIndex=i===cursor?0:-1;
   b.onfocus=()=>{
    board.children[cursor].tabIndex=-1;
    cursor=i;b.tabIndex=0
   };
   b.onkeydown=e=>{
    const n=i+({ArrowRight:1,ArrowLeft:-1,ArrowUp:-base.width,ArrowDown:base.width}[e.key]??0);
    if(n!==i){e.preventDefault();if(neighbors(i).includes(n))board.children[n].focus()}
   }
  });
  if(Number.isInteger(focus))board.children[focus].focus({preventScroll:true});
  $('rmRoute').dataset.ok=String(Boolean(r&&!r.missing));
  $('rmRoute').textContent=!r?'Blocked route. Connect S to the beacon and the flag with land.':r.missing?'A gem is cut off. Move it or build a land bridge.':
      (r.points.length-1)+' steps  ·  '+r.cost+' fuel needed  ·  '+(r.cost+state.reserve)+' available. Dots show the route.';
  if(base.chapters[which].exits.length>1)$('rmBranches').textContent+='  ·  Player choice';
 }
 function remember(reset=false){
  history.push({which,chart:clone(state.charts[which]),reset});
  if(history.length>100)history.shift()
 }
 function paint(i){
  const c=state.charts[which],f=feature(c,i);
  if(['Start','Gate','Beacon','Gem'].includes(f)){
   status.textContent='Move the '+f.toLowerCase()+' first. Select its brush and choose an empty tile.';return
  }
  if(f===brush)return;
  remember();c.storms=c.storms.filter(n=>n!==i);c.tiles[i]=brush==='Water'?2:0;
  if(brush==='Storm')c.storms.push(i);
  if(brush==='Start')c.start=i;
  if(brush==='Gate')c.gate=i;
  if(brush==='Beacon')c.signal=i;
  if(brush.startsWith('Gem '))c.coins[Number(brush.at(-1))-1]=i;
  redraw(i)
 }
 function clean(value,limit){
  return typeof value==='string'&&value.trim().length>0&&value.length<=limit&&!/[\x00-\x1f\x7f]/.test(value)&&Array.from(value).every(ch=>ch.codePointAt(0)<55296||ch.codePointAt(0)>57343)
 }
 function valid(doc){
  const exact=(o,keys)=>o!==null&&typeof o==='object'&&!Array.isArray(o)&&
     Object.keys(o).length===keys.length&&keys.every(k=>Object.hasOwn(o,k));
  if(!exact(doc,'schema template title hero palette reserve charts'.split(' '))||doc.schema!==format||
     doc.template!==template||!exact(doc.hero,Object.keys(fields))||
     Object.keys(fields).some(k=>k!=='palette'&&doc.hero[k]!==fields[k])||
     typeof doc.hero.palette!=='string'||!Object.hasOwn(art.skins,doc.hero.palette)||
     typeof doc.palette!=='string'||!Object.hasOwn(palettes,doc.palette)||
     !clean(doc.title,96)||![0,3,6,10,15,20,30,50].includes(doc.reserve)||!Array.isArray(doc.charts)||doc.charts.length!==6)return false;
  const n=base.width*base.height;
  return doc.charts.every(c=>{
   if(!exact(c,'tiles storms coins start signal gate objective'.split(' '))||!clean(c.objective,160)||
    !Array.isArray(c.tiles)||c.tiles.length!==n||!c.tiles.every(v=>[0,1,2].includes(v))||
    !Array.isArray(c.storms)||!Array.isArray(c.coins)||c.coins.length!==3)return false;
   const targets=[...c.storms,...c.coins,c.start,c.signal,c.gate];
   return targets.length===new Set(targets).size&&targets.every(i=>Number.isInteger(i)&&i>=0&&i<n&&c.tiles[i]!==2)
  })
 }
 function saveState(){
  if(!valid(state))throw Error('Check the title, chapter text and costume.');
  return clone(state)
 }
 function compile(){
  const game=clone(base);game.title=state.title;game.colors=palettes[state.palette];
  game.settings.palette=state.palette;game.settings.difficulty='custom';game.settings.reserve=state.reserve;
  game.chapters=state.charts.map((c,i)=>{
   const r=route(c);
   if(!r||r.missing)throw Error('Fix the route on chart '+(i+1)+' before playing.');
   return {route:r.points,fuel:r.cost+state.reserve,objective:c.objective,exits:base.chapters[i].exits,
           coins:c.coins.slice(),signal:c.signal,storms:c.storms.slice(),tiles:c.tiles.slice()}
  });
  return game
 }
 async function output(mode){
  touch('Checking all six charts…');const token=serial;
  try{
   const doc=saveState();
   if(mode==='save'){
    download(new Blob([JSON.stringify(doc)],{type:'application/json'}),'frontier-remix.json');
    status.textContent='Remix saved. Use Open remix to restore it here.';return
   }
   const game=compile(),art=hero();
   const {html,zip}=await remixExport(game,art,templates,doc);
   if(token!==serial)return;
   if(mode==='play'){
    const frame=document.createElement('iframe');frame.setAttribute('sandbox','allow-scripts');
    frame.title='Play '+game.title;frame.srcdoc=html;preview.append(frame);
    frame.scrollIntoView({block:'nearest'});frame.focus()
   }else if(mode==='zip')download(new Blob([zip],{type:'application/zip'}),'frontier-remix.zip');
   else download(new Blob([html],{type:'text/html;charset=utf-8'}),'frontier-remix.html');
   status.textContent='Six routes checked. '+(mode==='play'?'Click the game to use the keyboard.':'Keep the remix JSON to edit later.')
  }catch(e){if(serial===token)status.textContent=e.message}
 }
 $('rmUndo').onclick=()=>{
  const item=history.pop();
  if(!item)return;
  which=item.which;select.value=String(which);
  if(!item.reset)item.chart.objective=state.charts[which].objective;
  state.charts[which]=item.chart;redraw()
 };
 $('rmReset').onclick=()=>{remember(true);state.charts[which]=edit(base.chapters[which]);redraw()};
 $('rmTitle').oninput=e=>{state.title=e.target.value;touch()};
 $('rmStory').oninput=e=>{state.charts[which].objective=e.target.value;touch()};
 $('rmColors').onchange=e=>{state.palette=e.target.value;redraw()};
 $('rmFuel').onchange=e=>{state.reserve=Number(e.target.value);redraw()};
 $('rmSkin').onchange=e=>{touch();state.hero.palette=e.target.value;paintHero()};
 for(const name of brushNames)btn($('rmTools'),name,()=>selectBrush(name));
 select.onchange=()=>{which=Number(select.value);redraw()};
 for(const key of ['Save','Play','Page','Zip'])$('rm'+key).onclick=()=>output(key.toLowerCase());
 $('rmOpen').onclick=()=>$('rmInput').click();
 $('rmInput').onchange=async e=>{
  const file=e.target.files[0];e.target.value='';if(!file)return;
  const token=++serial;
  try{
   if(file.size>32768)throw Error();
   const doc=JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(await file.arrayBuffer()));
   if(token!==serial)return;
   if(doc?.schema===format&&doc.template!==template){
    status.textContent='Open this remix with its original Frontier campaign.';return
   }
   if(!valid(doc))throw Error();
   begin(doc);
   status.textContent='Remix opened. All six charts are ready for editing.'
  }catch{
   if(token===serial)status.textContent='Choose a remix JSON for the same character, equipment, palette and animation settings.'
  }
 };
 begin()
}
