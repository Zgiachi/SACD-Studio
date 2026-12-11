"""Compatibility shim for `sacd_studio.core.dst_encoder`."""

import sys as _sys
from sacd_studio.core import dst_encoder as _impl

_sys.modules[__name__] = _impl
