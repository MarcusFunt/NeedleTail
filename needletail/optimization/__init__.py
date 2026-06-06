"""CFD optimization helpers for NeedleTail."""

from .candidate import TrialResult, candidate_hash
from .search_space import SearchSpace

__all__ = ["SearchSpace", "TrialResult", "candidate_hash"]
