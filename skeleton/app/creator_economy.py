"""Replay an isolated crafting job and a guarded sale using the gameplay economy."""
from __future__ import annotations

import json
import re
import sys

# CLI help, API checks and defaults share one set of integer ranges.
_CONTROLS = {
    "tick": (0, 10_000, 100, "observe the job at this tick"),
    "price": (1, 10_000, 50, "gold per ingot offered by the buyer"),
    "quantity": (1, 100, 5, "ingots to craft and sell together"),
    "ore": (0, 1_000, 100, "starting units of ore"),
    "coal": (0, 1_000, 40, "starting units of coal"),
    "waste_bps": (0, 5_000, 1_000, "material waste in basis points (100 = 1%)"),
}


def add_parser(sub):
    parser = sub.add_parser("economy-lab", allow_abbrev=False,
                            help="balance a crafting recipe and its sale offline",
                            description="Smelt one ingot per 10 ticks from 3 ore and 1 coal plus waste. "
                                        "All stock and gold are temporary.")
    for key, (low, high, default, label) in _CONTROLS.items():
        parser.add_argument("--" + key.replace("_", "-"), default=str(default), metavar="N",
                            help=f"{label} ({low}–{high}, default {default})")
    parser.add_argument("--json", dest="as_json", action="store_true", help="print a machine-readable report")


def simulate(*, tick=100, price=50, quantity=5, ore=100, coal=40, waste_bps=1_000) -> dict:
    """Run a fresh deterministic market. Prices and fees are integer gold."""
    from skeleton.economy.gameplay.core import GameplayEconomy
    from skeleton.economy.gameplay.industry import Blueprint, IndustryConfig, IndustrySystem
    from skeleton.economy.gameplay.industry.jobs import DELIVERED, QUEUED, RUNNING
    from skeleton.economy.gameplay.market import MarketGuard, MarketIntegrityError
    from skeleton.simulation.economy.sim import BPS, CurrencySpec, FaucetSpec, ItemSpec, SinkSpec

    settings = dict(tick=tick, price=price, quantity=quantity, ore=ore, coal=coal, waste_bps=waste_bps)
    for name, value in settings.items():
        low, high, _, _ = _CONTROLS[name]
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f"--{name.replace('_', '-')} requires an integer from {low} to {high}")

    econ = GameplayEconomy(
        [CurrencySpec("gold")],
        items=[ItemSpec(item, "gold", max_stack=1_000, vendor_buy_price=buy, vendor_sell_price=sell)
               for item, buy, sell in (("ore", 10, 8), ("coal", 4, 2), ("ingot", 55, 45))],
        faucets=[FaucetSpec("capital", "gold", amount=10_000)],
        sinks=[SinkSpec("install", "gold", flat=2, bps=100), SinkSpec("research", "gold", flat=1)],
        market_tax_bps=500,
    )
    for owner in ("smith", "buyer"):
        econ.open_account(owner)
        econ.grant("capital", owner, tick=0)
    for item, amount in (("ore", ore), ("coal", coal)):
        if amount:
            econ.grant_items("stockpile", "smith", item, amount)

    recipe = Blueprint("smelt", "ingot", 1, (("ore", 3), ("coal", 1)), base_ticks=10, waste_bps=waste_bps)
    system = IndustrySystem(econ, IndustryConfig("gold", "install", "research"), [recipe])
    guard = MarketGuard(econ)
    low, high = guard.band("ingot")
    needs = recipe.materials(quantity)
    required = {item: row["used"] + row["lost"] for item, row in needs.items()}
    missing = {item: n - settings[item] for item, n in required.items() if n > settings[item]}
    system.queue_build("smith", "smelt", quantity, tick=0)
    system.advance(tick)
    job, = system.jobs("smith")
    # Value consumed stock at the same vendor midpoint used for job valuation.
    materials_cost = sum(system.value_of(item) * n for item, n in required.items())
    cost = materials_cost + job["fee"]
    # The tax is rounded up on the full sale. Find the least whole unit price
    # whose after-tax proceeds cover the recipe and installation fee.
    denominator = quantity * (BPS - econ.market_tax_bps)
    break_even = (cost * BPS + denominator - 1) // denominator
    status = job["status"]
    sale = margin = None
    if status == QUEUED:
        advice = "Add " + " and ".join(f"{n} {item}" for item, n in sorted(missing.items())) + " to start."
    elif status == RUNNING:
        advice = f"Advance to tick {job['end']} before selling."
    elif status == DELIVERED:
        try:
            sale = guard.fill("smith", "buyer", "ingot", quantity, price * quantity, tick)
        except MarketIntegrityError as exc:
            status = "refused"
            advice = f"Trade refused ({exc}). Offer {low}–{high} gold per ingot."
        else:
            status = "traded"
            margin = sale["seller_net"] - cost
            if break_even > high:
                advice = "Reduce waste or increase batch size. No permitted price covers this batch."
            elif margin < 0:
                advice = f"Raise the price to at least {break_even} gold per ingot to cover costs."
            else:
                advice = f"Batch covers costs. Keep the price between {max(low, break_even)} and {high} gold per ingot."
    else:
        advice = "Free inventory space to collect the finished batch."

    conservation = system.audit()
    if not conservation["ok"]:
        status = "audit_failed"
        advice = "Do not use this balance. Check " + ", ".join(
            key for key, passed in conservation["checks"].items() if not passed
        ) + "."
    return {
        "schema": "skeleton.creator.economy_lab.v1", "settings": settings,
        "ok": status == "traded", "status": status, "advice": advice,
        "job": job, "required": required, "missing": missing, "sinks": system.sink_report(),
        "materials_cost": materials_cost, "break_even_price": break_even, "price_band": [low, high],
        "sale": sale, "margin": margin, "refusals": guard.refusals(),
        "gold": econ.flow_report("gold"), "conservation": conservation,
        "accounts": {owner: {"gold": econ.balance(owner, "gold"), "items": econ.inventory(owner).stacks}
                     for owner in econ.owners()},
    }


def run(args) -> int:
    values = {}
    for key in _CONTROLS:
        value = getattr(args, key)
        values[key] = int(value) if isinstance(value, str) and re.fullmatch(r"[0-9]{1,5}", value) else value
    try:
        report = simulate(**values)
    except ValueError as exc:
        if args.as_json:
            print(json.dumps({"ok": False, "status": "invalid", "error": str(exc)}))
        else:
            print(str(exc), file=sys.stderr)
        return 2
    if args.as_json:
        print(json.dumps(report, sort_keys=True, allow_nan=False))
    else:
        costs, needs = report["sinks"], report["required"]
        print(f"Economy lab   /   Tick {args.tick}   /   {report['status']}")
        print(f"Batch of {args.quantity} ingots needs {needs['ore']} ore and {needs['coal']} coal.")
        print(f"Installation {costs['install_fees']} gold   /   Waste {costs['craft_loss_units']} units")
        print(f"Break-even price {report['break_even_price']} gold per ingot")
        if report["sale"]:
            print(f"Sale {report['sale']['price']} gold   /   Tax {report['sale']['tax']} gold   /   "
                  f"Margin {report['margin']} gold")
        print("Conservation passed." if report["conservation"]["ok"] else "Conservation failed.")
        print(report["advice"])
    return 0 if report["ok"] else 1
