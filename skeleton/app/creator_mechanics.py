"""Use canonical Jeeves readings and Forge project bytes in the desktop lab."""
from __future__ import annotations

from base64 import b64encode
from hashlib import sha256
from html import escape
import json
import re


def catalog() -> tuple[dict, ...]:
    from skeleton.jeeves.ecosystem.mechanics import mechanic_catalog

    return tuple(mechanic_catalog()["families"])


def options(rule: dict, genre: str) -> list:
    from skeleton.forge.mechanic_game import GENRES

    return [
        ("genre", "Godot game", GENRES, genre),
        ("variant", "Variant", (1, rule["count"]), "1"),
        *((f"control_{c['key']}", c["label"], (c["min"], c["max"]), str(c["initial"]))
          for c in rule["controls"]),
    ]


def selection(fields: dict) -> tuple[dict, dict, dict]:
    """Only known families and their exact integer controls may reach a rule."""
    from skeleton.jeeves.ecosystem.mechanics import mechanic_preview
    from skeleton.forge.mechanic_game import GENRES

    rule = next((r for r in catalog() if r["key"] == fields["family"]), None)
    if not rule or fields["genre"] not in GENRES:
        raise ValueError("unknown mechanic")
    names = {f"control_{c['key']}" for c in rule["controls"]}
    if set(fields) != {"family", "genre", "variant", *names}:
        raise ValueError("control mismatch")

    def integer(name):
        raw = fields[name]
        if type(raw) is not str or not re.fullmatch(r"-?[0-9]{1,5}", raw):
            raise ValueError("integer required")
        return int(raw)

    defaults = {c["key"]: c["initial"] for c in rule["controls"]}
    values = {k: integer("control_" + k) for k in defaults}
    request = dict(family=rule["key"], variant=integer("variant"), controls=values)
    current = mechanic_preview(**request)
    initial = current if values == defaults else mechanic_preview(**{**request, "controls": defaults})
    return request, current, initial


def build(fields: dict) -> tuple[bytes, str]:
    from skeleton.app.mechanic_build import checked_export

    request, current, initial = selection(fields)
    payload, game = checked_export(request, fields["genre"], current)
    summary = current["note"]
    if current != initial:
        summary += "\n\nAt default settings\n" + "\n".join(initial["lines"])
    summary += (
        "\n\nGodot 4   /   " + game["genre"].replace("_", " ").title()
        + "\n" + game["effect"]
        + "\n\nTry the field challenge in your browser. For the full game, extract the ZIP, "
          "import project.godot in Godot 4 and press F5."
    )
    return payload, summary


def challenge_page(raw: bytes) -> bytes:
    """Render a local practice round from a freshly built, approved project."""
    from skeleton.forge.mechanic_game import field_challenge

    if not 0 < len(raw) <= 16384:
        raise ValueError("invalid field log")
    data = json.loads(raw)
    rebuilt = field_challenge(**data["input"], genre=data["genre"])
    if json.dumps(data, sort_keys=True, allow_nan=False) != json.dumps(rebuilt, sort_keys=True):
        raise ValueError("field log does not match the installed rules")
    options_html = "".join(
        f'<button class="answer"><b>{i}</b> {escape(value)}</button>'
        for i, value in enumerate(rebuilt["options"], 1)
    )
    script = f"const answer={rebuilt['correct']};" + _SCRIPT
    pin = b64encode(sha256(script.encode()).digest()).decode()
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'sha256-{pin}'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>{escape(rebuilt["title"])} · Jeeves</title><style>{_STYLE}</style></head>
<body><main><header><span>JEEVES &nbsp; / &nbsp; FIELD CHALLENGE</span><strong id="score">0 pts</strong></header>
<h1>{escape(rebuilt["title"])}</h1><p>{escape(rebuilt["prompt"])}</p>
<div id="choices">{options_html}</div>
<details><summary>Reveal a clue</summary><p>{escape(rebuilt["hint"])}</p></details>
<p id="status" role="status">Choose one reading. Press 1, 2 or 3 to answer.</p>
<div hidden id="result"><p>{escape(rebuilt["explanation"])}</p>
<button id="retry">Try again</button></div>
<footer>Practice only · Open your saved project in Godot 4 to play the full game.</footer>
</main><script>{script}</script></body></html>""".encode()


_STYLE = """
*{box-sizing:border-box}body{background:#091722;color:#eff6f4;margin:0;font:17px/1.6 system-ui}
main{max-width:42rem;margin:4vh auto;padding:clamp(1rem,4vw,3rem)}header{display:flex;
align-items:center;justify-content:space-between;gap:1rem;letter-spacing:.12em;color:#84eed5;font-size:.77rem}
strong{color:#ffcf86;white-space:nowrap;font-size:1.1rem}h1{font:2.4rem/1.12 Georgia,serif}
#choices{display:grid;gap:.7rem;margin:1.6rem 0}button{cursor:pointer;color:#fff;background:#173449;
border:2px solid #41617a;padding:.9rem 1.2rem;border-radius:.7rem;text-align:left;font:inherit;overflow-wrap:anywhere}
b{color:#ffcf86;margin-right:1rem}button:hover:enabled,button:focus-visible,summary:focus-visible{outline:3px solid #84eed5}
button:disabled{cursor:default;color:#c2cdd7}button.correct{background:#124839;border-color:#84eed5;color:white}
button.missed{border-color:#ffad91}summary{color:#84eed5;cursor:pointer}#status{color:#ffcf86}
footer{font-size:.9rem;margin-top:2rem;border-top:1px solid #41617a;padding-top:1rem;color:#acbfce}
"""

_SCRIPT = """
const choices = [...document.querySelectorAll('.answer')];
const statusLine = document.getElementById('status'), score = document.getElementById('score');
const result = document.getElementById('result'), retry = document.getElementById('retry');
const start = statusLine.textContent;
function select(i) {
  if (!result.hidden) return;
  choices.forEach((b,j) => {
    b.disabled = true;
    if (j === answer) b.classList.add('correct');
    else if (j === i) b.classList.add('missed');
  });
  result.hidden = false;
  score.textContent = i === answer ? '250 pts' : '0 pts';
  statusLine.textContent = (i === answer ? 'Correct. ' : 'Missed. ') + 'Reading ' + (answer+1) + ' matches the rule.';
  retry.focus();
}
choices.forEach((button,i) => button.onclick = () => select(i));
retry.onclick = () => {
  choices.forEach(button => {button.disabled = false; button.className = 'answer'});
  score.textContent = '0 pts';
  statusLine.textContent = start;
  result.hidden = true;
  document.querySelector('details').open = false;
  choices[0].focus();
};
document.addEventListener('keydown', e => {
  if (!e.repeat && !e.ctrlKey && !e.metaKey && !e.altKey && /^[123]$/.test(e.key)) select(Number(e.key)-1);
});
"""
