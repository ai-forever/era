"""Session product API: durable staging, explicit trust, and one namespace per DB.

This module owns the lifecycle, not the semantic knowledge admission. CoreBackend
delegates classification, assembly, selection and publication to Era's actual FA.
Journals are deliberately outside the frozen memory database. A turn checkpoint
does not finish a task. An interrupted external operation is never replayed blindly.
"""

from __future__ import annotations

# Imported names are re-exported: they are this module's public surface.
from ..foundation.autonomy_journal import canonical as canonical, cleaned as cleaned, digest as digest, _label as _label
from .autonomy_backend import CoreBackend as CoreBackend
from .autonomy_core import PROCESS_OWNER as PROCESS_OWNER
from .autonomy_tasks import AutonomyTasks
from .host_signing import provision_host_key as provision_host_key, sign_host_event as sign_host_event


class AutonomyService(AutonomyTasks):
    """Session product API composed from the journal core, host-event and task layers."""
