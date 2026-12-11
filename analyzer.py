"""Compatibility shim for `sacd_studio.dsp.analyzer`."""

import sys as _sys
from sacd_studio.dsp import analyzer as _impl

_sys.modules[__name__] = _impl
