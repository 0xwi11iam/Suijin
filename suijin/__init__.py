"""Suijin - Autonomous Cyber Reasoning System"""

import json as _json
import warnings as _warnings

# NAMESPACE UNIFIER (2026-11-05): one module object per file, forever.
# Without this, suijin.modules.* and suijin.server.* are loaded as
# SEPARATE objects (same file, two Python objects) — the root cause of
# every "patch one, the other is live" bug and the order-dependent test
# flakes. Must be installed BEFORE any suijin submodule import.
#
# LAZY (audit 2026-12-03): importing the unifier here dragged
# suijin.server.* into every process — `import suijin` was enough to break
# the kernel's stdlib-purity invariant. The finder below is stdlib; it
# imports the real one the first time a suijin.modules.* name is looked up,
# which is when the mapping is actually needed.
import sys as _sys


class _LazyModulesToServerFinder:
    """Installs the real unifier finder on first use."""

    _impl = None

    def find_spec(self, fullname, path=None, target=None):
        if not fullname.startswith("suijin.modules."):
            return None
        if _LazyModulesToServerFinder._impl is None:
            from suijin.server.platform.lib.namespace_unifier import _ModulesToServerFinder

            _LazyModulesToServerFinder._impl = _ModulesToServerFinder()
        return _LazyModulesToServerFinder._impl.find_spec(fullname, path, target)


_sys.meta_path.insert(0, _LazyModulesToServerFinder())

# Third-party deprecation noise (langgraph serializer advisory) — must live
# HERE, at package init: every entrypoint imports `suijin` before anything
# can pull langgraph in, so this filter always wins the race. The filters
# that lived in main.py/cli.py installed too late when langgraph was
# imported at module level first.
_warnings.filterwarnings("ignore", message=".*allowed_objects.*")

# Single source of truth for the version: suijin/version.json
# importlib.resources works from a normal install AND from inside a zipapp
# (where Path(__file__).parent is not a real directory).
try:
    from importlib.resources import files as _files

    __version__ = _json.loads(_files("suijin").joinpath("version.json").read_text())["version"]
except Exception:  # noqa: BLE001 — frozen/zip exotic fallback
    __version__ = "0.0.0"
