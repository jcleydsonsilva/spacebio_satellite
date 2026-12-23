"""``resource``, the processor time of the programs a task runs: a module of macOS and Linux. Windows has none, and the analyses that read it need macOS or Linux anyway
(``toolbox.supported``); the rest of the program must start there all the same."""
from __future__ import annotations

try:
    import resource
except ModuleNotFoundError:                                          # Windows
    from types import SimpleNamespace

    resource = SimpleNamespace(RUSAGE_SELF=0, RUSAGE_CHILDREN=-1, getrusage=lambda who: SimpleNamespace(ru_utime=0.0, ru_stime=0.0, ru_maxrss=0))
