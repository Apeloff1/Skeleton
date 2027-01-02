"""Production ledger and guarded trade checks through the offline creator."""
import json

import pytest

from skeleton.app.cli import run_app_cli
from skeleton.app.creator_economy import simulate
from skeleton.app.offline_cli import main as offline


def test_trade_transfers_real_items_and_balances_money_after_rounding():
    result = simulate()
    assert result == simulate()
    assert result["status"] == "traded" and result["ok"]
    assert result["required"] == {"ore": 17, "coal": 6}
    assert result["job"]["used"] == {"ore": 15, "coal": 5}
    assert result["job"]["lost"] == {"ore": 2, "coal": 1}
    assert result["sinks"]["craft_loss_units"] == 3
    assert result["sale"] == {"price": 250, "tax": 13, "seller_net": 237}
    assert result["accounts"]["buyer"] == {"gold": 9750, "items": {"ingot": 5}}
    assert result["accounts"]["smith"] == {"gold": 10232, "items": {"ore": 83, "coal": 34}}
    assert result["gold"]["burned"] == 18
    assert result["margin"] == 61
    assert result["conservation"]["ok"] and all(result["conservation"]["checks"].values())


def test_shortage_waits_without_consuming_partial_stock_and_clock_controls_delivery():
    queued = simulate(ore=16, coal=4)
    assert queued["status"] == "queued" and queued["missing"] == {"ore": 1, "coal": 2}
    assert queued["accounts"]["smith"]["items"] == {"ore": 16, "coal": 4}
    assert queued["sinks"]["craft_input_units"] == queued["sinks"]["craft_loss_units"] == 0
    assert queued["gold"]["burned"] == queued["job"]["fee"]
    running = simulate(tick=49)
    assert running["status"] == "running" and running["sale"] is None
    assert running["job"]["end"] == 50 and running["conservation"]["ok"]
    assert simulate(ore=15, coal=5, waste_bps=0, tick=50)["ok"]


@pytest.mark.parametrize("price", [34, 66, 10000])
def test_refused_trade_preserves_delivered_stock_and_buyer_gold(price):
    result = simulate(price=price)
    assert result["status"] == "refused" and not result["ok"]
    assert result["refusals"][0]["reason"] == "price outside band"
    assert result["price_band"] == [35, 65]
    assert result["sale"] is None and result["margin"] is None
    assert result["accounts"]["smith"]["items"]["ingot"] == 5
    assert result["accounts"]["buyer"] == {"gold": 10000, "items": {}}
    assert result["conservation"]["ok"]


def test_break_even_includes_install_and_tax_and_keeps_negative_margin_visible():
    floor = simulate()["break_even_price"]
    assert simulate(price=floor)["margin"] >= 0 > simulate(price=floor-1)["margin"]
    assert simulate(price=35)["ok"] and simulate(price=65)["ok"]
    result = simulate(quantity=100, price=65, tick=10000, coal=1000, ore=1000, waste_bps=5000)
    assert result["ok"] and result["accounts"]["buyer"]["items"] == {"ingot": 100}


@pytest.mark.parametrize("change", [
    {"tick": -1}, {"tick": 10001}, {"price": 0}, {"quantity": 101}, {"quantity": True},
    {"ore": 0.5}, {"coal": 1001}, {"waste_bps": 5001},
])
def test_api_rejects_malformed_or_unbounded_inputs(change):
    with pytest.raises(ValueError):
        simulate(**change)


@pytest.mark.parametrize("entry", [offline, run_app_cli])
def test_console_and_application_share_one_report(entry, capsys):
    assert entry(["economy-lab", "--quantity", "4", "--price", "42", "--waste-bps", "0", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == simulate(quantity=4, price=42, waste_bps=0)
    assert entry(["economy-lab", "--tick", "0"]) == 1
    output = capsys.readouterr().out
    assert "Advance to tick 50" in output and "Conservation passed." in output
    assert entry(["economy-lab", "--price", "66", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "refused"
    assert entry(["economy-lab", "--quantity", "1.5", "--json"]) == 2
    failure = json.loads(capsys.readouterr().out)
    assert failure["status"] == "invalid" and "--quantity" in failure["error"]
