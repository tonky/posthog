"""
Facade for experiments product.

This module provides the public interface for other products to interact with experiments.
"""

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .api import count_running_experiments_needing_flag_calls_in_events, create_experiment
    from .contracts import CreateExperimentInput, Experiment, FeatureFlag

# Loaded on first use (PEP 562): light submodules such as `launch_signals` load in every process at
# startup, and importing one runs this file first, so eager `api`/`contracts` imports would drag
# experiments internals onto the django.setup() path.
_LAZY_EXPORTS: dict[str, str] = {
    "count_running_experiments_needing_flag_calls_in_events": ".api",
    "create_experiment": ".api",
    "CreateExperimentInput": ".contracts",
    "Experiment": ".contracts",
    "FeatureFlag": ".contracts",
}


def __getattr__(name: str) -> Any:
    mod_path = _LAZY_EXPORTS.get(name)
    if mod_path is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(mod_path, __name__), name)
    globals()[name] = value
    return value


__all__ = [
    "count_running_experiments_needing_flag_calls_in_events",
    "create_experiment",
    "CreateExperimentInput",
    "Experiment",
    "FeatureFlag",
]
