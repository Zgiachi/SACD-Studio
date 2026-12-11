"""Compatibility shim for `sacd_studio.services.metadata_lookup`."""

import sys as _sys
from sacd_studio.services import metadata_lookup as _impl

_sys.modules[__name__] = _impl
