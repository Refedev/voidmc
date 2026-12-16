"""Importable from an isolated worker even under unittest discovery."""
import sys
from mcserver.workers import _interp_context, _interp_light


def _inspect_worker(spec):
    import mcserver.workers as workers
    _, generator = _interp_context(spec)
    _, _, cache = _interp_light(2_000_000)
    imports = tuple(k for k in sys.modules if k.startswith('mcserver.modules.'))
    return len(workers._worker_state.generators), cache.hits, cache.misses, imports, generator.seed
