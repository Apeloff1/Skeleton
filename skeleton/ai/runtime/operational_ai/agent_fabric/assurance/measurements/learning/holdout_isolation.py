"""Independent holdout isolation fraction.

Independent, bounded measurement only: never grants release status or model authority.
"""
from __future__ import annotations
import math
from skeleton.ai.runtime.operational_ai.agent_fabric.core.canonical import canonical
from skeleton.ai.runtime.operational_ai.agent_fabric.core.errors import Invalid
FIELDS=('independent_test_cases', 'total_test_cases')
NAME='test_isolation_score'
DOMAIN='learning'

def measure(observations:dict[str,float])->dict:
    """Compute independent holdout isolation fraction from exactly the named input counters."""
    if not isinstance(observations,dict) or set(observations)!=set(FIELDS):
        raise Invalid('measurement requires exact approved counters')
    for key in FIELDS:
        value=observations[key]
        if type(value) not in (int,float) or not math.isfinite(value) or not 0<=value<=10**18:
            raise Invalid('counter must be finite, nonnegative, and bounded')
    if observations["independent_test_cases"] > observations["total_test_cases"]:
        raise Invalid("independent test cases exceed total test cases")
    independent_test_cases, total_test_cases=(float(observations[key]) for key in FIELDS)
    score=independent_test_cases/max(total_test_cases,1)
    if not math.isfinite(score) or abs(score)>10**35:
        raise Invalid('measurement exceeds finite result bound')
    raw=canonical(observations,ceiling=4096)
    from hashlib import sha256
    return {'schema':'agent.measurement.v1','domain':DOMAIN,'metric':NAME,
            'value':score,'inputs_sha256':sha256(raw).hexdigest(),
            'assessment':'observed-only-not-model-or-release-certification'}
