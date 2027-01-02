"""Self-contained rehearsal editor for a compiled offline story."""
from __future__ import annotations

from base64 import b64encode
from hashlib import sha256
from html import escape
import json

from skeleton.ai.game_builder.studio_ecosystem_scene_schedule import MAX_DURATION, MAX_TOTAL_TICKS
from skeleton.app.scene_schedule import rehearsal


def render_rehearsal(documents: dict, *, authorized: bool) -> tuple[bytes, dict]:
    if authorized is not True:
        raise PermissionError("rehearsal requires a local operator")
    receipt, cards = rehearsal(documents, [])
    rows = receipt["timeline"]
    if ([c["card_digest"] for c in cards] != [r["authored_card_digest"] for r in rows]
            or not receipt["replay_verified"]):
        raise ValueError("rehearsal does not match the story")
    items = []
    for i, (card, row) in enumerate(zip(cards, rows, strict=True)):
        cues = "".join(
            f'<dt>{escape(cue["kind"].replace("_", " ").capitalize())}</dt>'
            f'<dd>{escape(cue["text"])}</dd>' for cue in card["authored_cues"]
        )
        items.append(f"""<section>
<div class="num">{i+1:02d}</div><div class="copy">
<h2>{escape(card["site"].capitalize())}</h2>
<p>{escape(card["npc_name"])} · {escape(card["npc_role"])}</p>
<details><summary>Read scene cues</summary><dl>{cues}</dl></details></div>
<div class="controls"><label>Length<input type="number" min="1" max="{MAX_DURATION}"
 value="{row["duration_ticks"]}" required></label>
<label>Earliest start<input type="number" min="0" max="{MAX_TOTAL_TICKS}" value="0" required></label></div>
<div class="track"><div class="bar"></div></div><output></output></section>""")
    config = json.dumps(receipt, ensure_ascii=True, allow_nan=False, separators=(",", ":")).replace("<", r"\u003c")
    script = f'"use strict";const maxTicks = {MAX_TOTAL_TICKS};' + _SCRIPT
    pin = b64encode(sha256(script.encode()).digest()).decode("ascii")
    title = escape(documents["intent"]["title"])
    return (f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'sha256-{pin}'; object-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>Rehearsal · {title}</title><style>{_STYLE}</style></head>
<body><main><a href="index.html">← Story activities</a><header>
<div><p class="tag">SCENE REHEARSAL</p><h1>{title}</h1></div>
<strong id="length" aria-live="polite"></strong></header>
<p>Plan reading time in seconds. Each scene waits for its prerequisites and returning actors.
These estimates affect this rehearsal only.</p>
<form id="planner"><div class="tools">
<label>Actor break<input type="number" min="0" max="{MAX_DURATION}" required
 value="{receipt["schedule_request"]["npc_turnaround_ticks"]}" id="gap"></label>
<button id="reset-timing" type="button">Reset</button><button id="save" type="button">Save timing JSON</button>
</div>{''.join(items)}</form>
<details class="review"><summary>Verify your changes in Skeleton</summary>
<p>Save the timing file, then run this command in PowerShell from its folder.
The command uses the default all-users installation. Adjust the executable path if you installed elsewhere. Skeleton checks the story version and rebuilds the timeline.</p>
<code>Get-Content -Raw .\\{escape(receipt["project_id"])}-timing.json | &amp; "$env:ProgramFiles\\Skeleton\\SkeletonOffline.exe" scene-schedule --trusted-local-operator --project {escape(receipt["project_id"])} --expected-source {receipt["source_digest"]} --expected-session {receipt["session_digest"]} --schedule -</code>
</details></main>
<script type="application/json" id="initial">{config}</script>
<script>{script}</script></body></html>""".encode(), receipt)


_STYLE = """
*{box-sizing:border-box}body{margin:0;background:#0c1b22;color:#f7f0db;font:16px/1.5 system-ui}
main{max-width:58rem;margin:auto;padding:2rem 5% 4rem}header,.tools,.controls{display:flex;align-items:center;gap:1rem;flex-wrap:wrap}
header{justify-content:space-between;margin-top:2rem}h1,h2,p{margin:0}h1{font:normal clamp(2rem,5vw,3.25rem)/1.08 Georgia,serif}
h2{font-size:1.15rem}.tag{font-size:.75rem;letter-spacing:.17em}strong,.tag,dt,output,.num{color:#ffc878}
strong{font:1.6rem Georgia,serif}p{color:#bdced0}main>p{max-width:64ch;margin:1.2rem 0}
a,summary{color:#8ce5d4}summary,button{cursor:pointer}
section{background:#142d35;padding:1.25rem;margin:1rem 0;border-radius:1rem;display:grid;
grid-template-columns:auto 1fr auto;gap:.85rem;align-items:start;border:1px solid #285159}
.num{font:1.5rem Georgia,serif}details{margin-top:.7rem}dt{font-size:.85rem}dd{margin:0 0 .55rem}
label{display:grid;gap:.25rem;color:#d8e6e2;font-size:.85rem}
input,button{font:inherit;color:inherit;border-radius:.45rem;border:1px solid #518582;padding:.55rem;background:#0c2028}
input{width:7rem;font-size:1rem}input:invalid{border-color:#ff896a}button{align-self:end}
button:focus-visible,input:focus-visible,summary:focus-visible,a:focus-visible{outline:3px solid #ffcb7a}
#save{background:#8ce5d4;color:#102027;font-weight:650}#save:disabled{opacity:.45}
.track{grid-column:1/3;border-radius:.4rem;background:#081821;height:.65rem;align-self:center}
.bar{height:100%;background:#ffbd64;border-radius:inherit}output{font-variant-numeric:tabular-nums}
.review{padding-top:.7rem}code{display:block;overflow-wrap:anywhere;padding:1rem;background:#061318;margin-top:1rem}
@media(max-width:640px){section{grid-template-columns:auto 1fr}.controls,.track,output{grid-column:1/-1}.tools{gap:.6rem}}
"""

_SCRIPT = """
const proof = JSON.parse(document.querySelector('#initial').textContent);
const form = document.querySelector('#planner'), save = document.querySelector('#save');
const rows = [...form.querySelectorAll('section')], label = document.querySelector('#length');
function calculate() {
  save.disabled = true;
  function invalid(message) {
    label.textContent = message;
    for (const section of rows) {
      section.querySelector('.bar').style.width = '0';
      section.querySelector('output').textContent = '—';
    }
  }
  if (!form.checkValidity()) return invalid('Check the time fields');
  const gap = form.querySelector('#gap').valueAsNumber;
  const request = {npc_turnaround_ticks:gap, scene_ticks:Object.create(null), min_start_ticks:Object.create(null)};
  const ends = new Map(), spans = [];
  let total = 0;
  for (const [i, scene] of proof.timeline.entries()) {
    const [duration, minimum] = [...rows[i].querySelectorAll('input')].map(input => input.valueAsNumber);
    request.scene_ticks[scene.scene_id] = duration;
    if (minimum) request.min_start_ticks[scene.scene_id] = minimum;
    const actor = scene.prior_npc_scene;
    const start = Math.max(minimum, actor ? ends.get(actor) + gap : 0,
      ...scene.prerequisite_scenes.map(p => ends.get(p.scene_id)));
    const end = start + duration;
    if (!Number.isSafeInteger(end) || end > maxTicks) return invalid('Timeline too long');
    ends.set(scene.scene_id, end);
    spans.push({start, end, duration});
    total = Math.max(total, end);
  }
  label.textContent = total + ' seconds';
  spans.forEach(({start, end, duration}, i) => {
    const bar = rows[i].querySelector('.bar');
    bar.style.width = (duration / total * 100) + '%';
    bar.style.marginLeft = (start / total * 100) + '%';
    rows[i].querySelector('output').textContent = start + ' – ' + end + ' s';
  });
  save.disabled = false;
  return request;
}
form.addEventListener('submit', e => e.preventDefault());
form.addEventListener('input', calculate);
form.querySelector('#reset-timing').addEventListener('click', () => {
  form.reset();
  calculate();
});
save.addEventListener('click', () => {
  const request = calculate();
  if (!request) return;
  const data = new Blob([JSON.stringify(request, null, 2)], {type:'application/json'});
  const link = document.createElement('a');
  link.download = proof.project_id + '-timing.json';
  link.href = URL.createObjectURL(data);
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
});
calculate();
"""
