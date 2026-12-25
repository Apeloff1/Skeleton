"""Optional CS-300 validator self-test, bound to the inspected export.

Only the number of source files and the manifest digest enter the probe. These
checks give no authority to the project and never qualify a research layer.
"""
from __future__ import annotations

from hashlib import sha256
from types import ModuleType

from skeleton.cs300 import contract, layer_runner, registry
from skeleton.cs300.layers import (
    l001, l002, l003, l004, l005, l006, l007, l008, l009, l010,
    l011, l012, l013, l014, l015, l016, l017, l018, l019, l020,
    l021, l022, l023, l024, l025, l026, l027, l028, l029, l030,
    l031, l032, l033, l034, l035, l036, l037, l038, l039, l040,
    l041, l042, l043, l044, l045, l046, l047, l048, l049, l050,
    l051, l052, l053, l054, l055, l056, l057, l058, l059, l060,
    l061, l062, l063, l064, l065, l066, l067, l068, l069, l070,
    l071, l072, l073, l074, l075, l076, l077, l078, l079, l080,
    l081, l082, l083, l084, l085, l086, l087, l088, l089, l090,
    l091, l092, l093, l094, l095, l096, l097, l098, l099, l100,
    l101, l102, l103, l104, l105, l106, l107, l108, l109, l110,
    l111, l112, l113, l114, l115, l116, l117, l118, l119, l120,
    l121, l122, l123, l124, l125, l126, l127, l128, l129, l130,
    l131, l132, l133, l134, l135, l136, l137, l138, l139, l140,
    l141, l142, l143, l144, l145, l146, l147, l148, l149, l150,
    l151, l152, l153, l154, l155, l156, l157, l158, l159, l160,
    l161, l162, l163, l164, l165, l166, l167, l168, l169, l170,
    l171, l172, l173, l174, l175, l176, l177, l178, l179, l180,
    l181, l182, l183, l184, l185, l186, l187, l188, l189, l190,
    l191, l192, l193, l194, l195, l196, l197, l198, l199, l200,
    l201, l202, l203, l204, l205, l206, l207, l208, l209, l210,
    l211, l212, l213, l214, l215, l216, l217, l218, l219, l220,
    l221, l222, l223, l224, l225, l226, l227, l228, l229, l230,
    l231, l232, l233, l234, l235, l236, l237, l238, l239, l240,
    l241, l242, l243, l244, l245, l246, l247, l248, l249, l250,
    l251, l252, l253, l254, l255, l256, l257, l258, l259, l260,
    l261, l262, l263, l264, l265, l266, l267, l268, l269, l270,
    l271, l272, l273, l274, l275, l276, l277, l278, l279, l280,
    l281, l282, l283, l284, l285, l286, l287, l288, l289, l290,
    l291, l292, l293, l294, l295, l296, l297, l298, l299, l300,
)

# Closed set for static packaging. Archive content never determines an import.
_LAYERS = (
    l001, l002, l003, l004, l005, l006, l007, l008, l009, l010,
    l011, l012, l013, l014, l015, l016, l017, l018, l019, l020,
    l021, l022, l023, l024, l025, l026, l027, l028, l029, l030,
    l031, l032, l033, l034, l035, l036, l037, l038, l039, l040,
    l041, l042, l043, l044, l045, l046, l047, l048, l049, l050,
    l051, l052, l053, l054, l055, l056, l057, l058, l059, l060,
    l061, l062, l063, l064, l065, l066, l067, l068, l069, l070,
    l071, l072, l073, l074, l075, l076, l077, l078, l079, l080,
    l081, l082, l083, l084, l085, l086, l087, l088, l089, l090,
    l091, l092, l093, l094, l095, l096, l097, l098, l099, l100,
    l101, l102, l103, l104, l105, l106, l107, l108, l109, l110,
    l111, l112, l113, l114, l115, l116, l117, l118, l119, l120,
    l121, l122, l123, l124, l125, l126, l127, l128, l129, l130,
    l131, l132, l133, l134, l135, l136, l137, l138, l139, l140,
    l141, l142, l143, l144, l145, l146, l147, l148, l149, l150,
    l151, l152, l153, l154, l155, l156, l157, l158, l159, l160,
    l161, l162, l163, l164, l165, l166, l167, l168, l169, l170,
    l171, l172, l173, l174, l175, l176, l177, l178, l179, l180,
    l181, l182, l183, l184, l185, l186, l187, l188, l189, l190,
    l191, l192, l193, l194, l195, l196, l197, l198, l199, l200,
    l201, l202, l203, l204, l205, l206, l207, l208, l209, l210,
    l211, l212, l213, l214, l215, l216, l217, l218, l219, l220,
    l221, l222, l223, l224, l225, l226, l227, l228, l229, l230,
    l231, l232, l233, l234, l235, l236, l237, l238, l239, l240,
    l241, l242, l243, l244, l245, l246, l247, l248, l249, l250,
    l251, l252, l253, l254, l255, l256, l257, l258, l259, l260,
    l261, l262, l263, l264, l265, l266, l267, l268, l269, l270,
    l271, l272, l273, l274, l275, l276, l277, l278, l279, l280,
    l281, l282, l283, l284, l285, l286, l287, l288, l289, l290,
    l291, l292, l293, l294, l295, l296, l297, l298, l299, l300,
)


def _probe(module: ModuleType, ordinal: int, layer: str, files: int, bound: int) -> tuple[str, ...]:
    if (module.LAYER_ID, module.ORDINAL) != (layer, ordinal):
        raise ValueError("Layer registration mismatch")
    key = module.TITLE_KEY
    card = {
        "layer": layer, "bound": bound, "authority_expansion": False, "stored_prose": 0,
        "generation": ordinal, "finality": layer, key: files,
    }
    # Strata use the first three title words. The layer matrix uses the full title.
    short_key = "_".join(key.split("_")[:3])
    stratum = registry._registered_stratum(layer_runner.stratum_of(layer))
    try:
        accepted = stratum.admit(layer, {**card, short_key: files})
    except stratum.StratumReject as exc:
        raise ValueError("Stratum refusal") from exc
    if accepted.get("key") != short_key or accepted.get("admitted") is not True:
        raise ValueError("Stratum mismatch")
    normal = module.build(card)
    edge = module.build({**card, key: bound})
    if edge["cost"] - normal["cost"] != bound - files:
        raise ValueError("Boundary cost mismatch")
    # Exercise refusals first. Never synthesize a passing case for a failed refusal.
    for mutation, reason in (
        ({"authority_expansion": True}, "authority expansion"),
        ({key: bound + 1}, "bound"),
        ({"failed": True, "opened": True}, "failure opened"),
        ({"generation": ordinal - 1}, "recovery"),
    ):
        try:
            module.build({**card, **mutation})
        except module.LayerReject as exc:
            if exc.reason != reason:
                raise ValueError("Incorrect refusal") from exc
        else:
            raise ValueError("Missing refusal")
    recovered = module.build(card)
    if recovered != normal or recovered.get("state") != "restore":
        raise ValueError("Recovery mismatch")
    matrix = {**card, "cases": {
        "normal": {key: files}, "adversarial": {"accepted": False},
        "boundary": {"at_bound": True}, "failure": {"failed": True, "opened": False},
        "recovery": {"restored": True, "generation": ordinal},
    }}
    receipt = module.build(matrix)
    expected = contract.run(layer, key, ordinal, matrix)
    if (receipt.get("cases") != expected["cases"] or receipt.get("cost") != files + ordinal
            or receipt.get("key") != key or receipt.get("layer") != layer
            or receipt.get("built") is not True or receipt.get("stub") is not False):
        raise ValueError("Case matrix mismatch")
    return tuple(row["digest"] for row in (accepted, normal, edge, receipt, expected))


def check_layers(manifest: str, files: int, bound: int) -> dict:
    """Report local validator integrity without returning source data or exception text."""
    if type(files) is not int or type(bound) is not int or not 1 <= files <= bound <= 1024:
        raise ValueError("Invalid layer probe size")
    catalog = layer_runner.layer_ids()
    if len(catalog) != 300 or len(_LAYERS) != len(catalog):
        raise ValueError("Incomplete CS-300 installation")
    digest = sha256(bytes.fromhex(manifest))
    failed = []
    for ordinal, (layer, module) in enumerate(zip(catalog, _LAYERS, strict=True), 1):
        try:
            for item in _probe(module, ordinal, layer, files, bound):
                digest.update(bytes.fromhex(item))
        except (AttributeError, KeyError, TypeError, ValueError, contract.ContractReject, module.LayerReject):
            failed.append(layer)
    return {"checked": len(catalog), "failed": failed, "passed": not failed,
            "receipt_sha256": None if failed else digest.hexdigest(), "release_certified": False}
