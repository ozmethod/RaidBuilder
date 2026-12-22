"""Shared, platform-aware CP-SAT worker selection."""

import os

AUTO_WORKER_CAP = 16


def available_cpu_count():
    """Logical CPUs available to this process, with older Python fallbacks."""
    process_count = getattr(os, "process_cpu_count", None)
    if process_count is not None:
        count = process_count()
        if count:
            return count
    affinity = getattr(os, "sched_getaffinity", None)
    if affinity is not None:
        try:
            count = len(affinity(0))
            if count:
                return count
        except OSError:
            pass
    return os.cpu_count() or 1


def solver_worker_count(settings):
    """Zero/missing selects automatically; positive counts are explicit limits."""
    requested = settings.get("num_workers", 0)
    if type(requested) is not int or requested < 0:
        raise ValueError("solver.num_workers must be zero (automatic) or a positive integer.")
    available = max(1, available_cpu_count())
    return min(available, requested or AUTO_WORKER_CAP)
