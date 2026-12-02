"""Temperature incidents (high / low against the carried order's limits, offline).

Public interface: `app.features.incidents.service`. See docs/specs/incidents.md.
"""

from app.features.incidents import handlers as _handlers  # noqa: F401 - registers event handlers
