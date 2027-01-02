// Build a standalone Frontier player and a Godot source project offline.
async function remixExport(game, hero, templates, design) {
  if (!globalThis.crypto?.subtle) {
    throw new Error('Open this editor in a browser with Web Crypto enabled to export your remix.');
  }
  const encoder = new TextEncoder();
  const encode = text => encoder.encode(text);
  const data = JSON.stringify(game);
  const character = JSON.stringify({
    title: hero.title, frames: hero.frames, animations: hero.animations
  });
  const settings = JSON.stringify(design);
  const {page, script, project, scene, gd, guide} = templates;
  if (![data, character, settings, page, script, project, scene, gd, guide, hero.png]
      .every(value => typeof value === 'string' && value.length)) {
    throw new Error('The campaign, character or project files are incomplete.');
  }

  const pngSource = hero.png;
  const png = Uint8Array.from(atob(pngSource), c => c.charCodeAt(0));
  if (png.length < 33 || ![137,80,78,71,13,10,26,10].every((v,i) => png[i] === v)) {
    throw new Error('Select a character with a PNG sprite sheet.');
  }
  const imageHeader = new DataView(png.buffer);
  const width = imageHeader.getUint32(16), height = imageHeader.getUint32(20);
  for (const action of ['idle','north','east','south','west']) {
    const cycle = hero.animations?.[action];
    if (!Array.isArray(cycle) || !cycle.length) throw new Error('Missing character animation for '+action+'.');
    for (const frame of cycle) {
      const [rect, duration] = hero.frames?.[frame] || [];
      if (!Array.isArray(rect) || rect.length !== 4 || !rect.every(Number.isSafeInteger) ||
          rect[0] < 0 || rect[1] < 0 || rect[2] < 1 || rect[3] < 1 ||
          rect[0]+rect[2] > width || rect[1]+rect[3] > height ||
          !Number.isSafeInteger(duration) || duration < 1) {
        throw new Error('Invalid character frame for '+action+'.');
      }
    }
  }

  // Keep data inert even when names contain HTML, dollar signs, marker names
  // or JavaScript line separators. Preserve literal property names via JSON.parse.
  const inline = text => JSON.stringify(text).replace(/[<>&\u2028\u2029]/g,
    ch => '\\u'+ch.charCodeAt(0).toString(16).padStart(4,'0'));
  const title = String(game.title).replace(/[&<>"']/g, c => ({
    '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'
  })[c]);
  if (!['@DATA@','@TITLE@','@SCRIPT@','@GUIDE@','@HASH@',"default-src 'none';"]
      .every(key => page.includes(key))) {
    throw new Error('The Frontier player template is incomplete.');
  }
  const digest = await crypto.subtle.digest('SHA-256', encode(script));
  const slots = {
    '@TITLE@': title, '@SCRIPT@': script,
    '@DATA@': inline({game:JSON.parse(data), character:JSON.parse(character), png:pngSource}),
    '@GUIDE@': '<canvas id="hero" role="img" width="64" height="64"></canvas>',
    '@HASH@': btoa(String.fromCharCode(...new Uint8Array(digest)))
  };
  const html = page.replace("default-src 'none';","default-src 'none';img-src data:;")
    .replace('</style>', '#guide{grid-template:100% / 100%}#guide canvas{width:94%;height:94%;border-radius:0;image-rendering:pixelated;filter:drop-shadow(0 2px 1px #061832)}h1,#mission,#options button{overflow-wrap:anywhere}</style>')
    .replace(/@(?:HASH|TITLE|SCRIPT|GUIDE|DATA)@/g, key => slots[key]);

  const readme = [
    'FRONTIER REMIX',
    '',
    'Extract the entire ZIP to a new folder. Open index.html to play offline.',
    'Move with the arrow keys or WASD. Collect the gold beacon and reach the mint gate.',
    'Diamonds add points. Storms cost extra fuel. Use the number keys to choose a chapter.',
    'H shows the trail. U undoes a move. R retries the chart. N restarts the campaign.',
    '',
    'To edit in Godot 4, import project.godot, let the assets load and press F5.',
    'Keep campaign.json, hero.json and hero.png beside main.gd. When exporting from',
    'Godot, include the JSON files in the non-resource export filters.',
    '',
    'remix.json stores your campaign settings. Keep a copy to reopen the design.',
    'The browser player has its own embedded data. Editing the Godot source files',
    'does not update index.html. Export a new remix to refresh both versions.'
  ].join('\r\n')+'\r\n';

  // ZIP32, stored entries. The fixed DOS date is 1980-01-01. Restrict filenames
  // to this manifest so title and mission text only ever appear in file data.
  const members = [
    ['index.html',html], ['project.godot',project], ['main.tscn',scene], ['main.gd',gd],
    ['campaign.json',data], ['hero.png',png], ['hero.json',character],
    ['guide.svg',guide], ['remix.json',settings], ['README.txt',readme]
  ];
  const table = new Uint32Array(256);
  for (let i=0; i<256; i++) {
    let v = i;
    for (let j=0; j<8; j++) v = (v>>>1) ^ ((v&1) ? 0xedb88320 : 0);
    table[i] = v;
  }
  const entries = members.map(([path, value]) => {
    const bytes = typeof value === 'string' ? encode(value) : value;
    let crc = 0xffffffff;
    for (const byte of bytes) crc = table[(crc^byte)&255] ^ (crc>>>8);
    return {name:encode(path), bytes, crc:(crc^0xffffffff)>>>0};
  });
  const total = entries.reduce((size,e) => size + 30 + 46 + 2*e.name.length + e.bytes.length, 22);
  if (total > 0xffffffff) throw new Error('The project is too large for a ZIP32 download.');
  const zip = new Uint8Array(total), view = new DataView(zip.buffer);
  let at = 0;
  function u16(n) { view.setUint16(at,n,true); at += 2; }
  function u32(n) { view.setUint32(at,n,true); at += 4; }
  function put(bytes) { zip.set(bytes,at); at += bytes.length; }
  function header(e) {
    u16(20); u16(0x800); u16(0); u16(0); u16(0x21);
    u32(e.crc); u32(e.bytes.length); u32(e.bytes.length);
    u16(e.name.length); u16(0);
  }
  for (const e of entries) {
    e.offset = at;
    u32(0x04034b50); header(e); put(e.name); put(e.bytes);
  }
  const directory = at;
  for (const e of entries) {
    u32(0x02014b50); u16(0x0314); header(e);
    u16(0); u16(0); u16(0); u32(0o100644 * 65536); u32(e.offset); put(e.name);
  }
  const directoryLength = at - directory;
  u32(0x06054b50); u16(0); u16(0); u16(entries.length); u16(entries.length);
  u32(directoryLength); u32(directory); u16(0);
  return {html,zip};
}
