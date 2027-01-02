// This function travels with the downloaded page. It observes the Frontier
// player's position, so keyboard, pointer and undo use the same animation.
function playAtlas(actor, pngData) {
  const surface = document.getElementById('hero');
  const pen = surface.getContext('2d');
  pen.imageSmoothingEnabled = false;
  surface.setAttribute('aria-label', actor.title);
  const image = new Image();
  const reduce = matchMedia('(prefers-reduced-motion: reduce)');
  const periods = {};
  for (const action of ['idle','north','east','south','west']) {
    periods[action] = actor.animations[action].reduce((sum,id) => sum + actor.frames[id][1], 0);
  }
  let pos = state.pos, chart = stage, action = 'idle', started = 0, until = 0, last = null;
  function animate(now) {
    const delta = state.pos - pos;
    if (stage !== chart) {
      action = 'idle';
      started = now;
    } else if (delta) {
      const next = delta === -1 ? 'west' : delta === 1 ? 'east' :
                   delta === -w ? 'north' : delta === w ? 'south' : 'idle';
      if (next !== action || now >= until) started = now;
      action = next;
      until = now + periods[action];
    } else if (action !== 'idle' && now >= until) {
      action = 'idle';
      started = now;
    }
    chart = stage;
    pos = state.pos;
    let tick = reduce.matches ? 0 : (now - started) % periods[action];
    for (const id of actor.animations[action]) {
      const [rect, duration] = actor.frames[id];
      if (tick < duration) {
        if (last !== id) {
          pen.clearRect(0,0,64,64);
          pen.drawImage(image,...rect,0,0,64,64);
          last = id;
        }
        break;
      }
      tick -= duration;
    }
    requestAnimationFrame(animate);
  }
  image.onload = () => requestAnimationFrame(animate);
  image.onerror = () => { document.getElementById('message').textContent = 'The character image could not be loaded.'; };
  image.src = 'data:image/png;base64,'+pngData;
}

playAtlas(remixData.character, remixData.png);
