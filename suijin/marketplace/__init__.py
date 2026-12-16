"""Split shim — the real package lives at suijin.server.marketplace (the client/server split, phase B)."""

import sys as _sys

import suijin.server.marketplace as _real

_sys.modules[__name__] = _real
