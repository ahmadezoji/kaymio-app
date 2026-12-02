"""Smart Product Discovery: mode-driven, low-cost AI-scored product discovery for auto-posts."""
from .engine import DiscoveryInsight, Selection, last_run_stats, run_smart_discovery
from .settings import SmartDiscoverySettings, load_settings

__all__ = [
    "DiscoveryInsight",
    "Selection",
    "SmartDiscoverySettings",
    "last_run_stats",
    "load_settings",
    "run_smart_discovery",
]
