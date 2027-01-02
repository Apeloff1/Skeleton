"""Legacy import names for the shared, authenticated Jeeves workspace client."""
from extensive.jeeves_full_production import (
    ExtensiveJeeves as ProductionJeeves1,
    FullSession as ProductionSession1,
)

__all__ = ["ProductionJeeves1", "ProductionSession1"]
