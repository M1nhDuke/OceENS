"""Low-level access and security: database, authentication, roles.

This file is the package's public surface: what an outside caller
can read in one pass to know what `core` offers beyond its
entry modules (`core.database`, `core.security`, `core.settings_store`...).

`check_survey_access_and_status` is re-exported here because `routers` needs
it: once a name is reached from outside the package, it is part of the
interface, and an interface name carries no leading underscore.
"""

from oceens.core.security import check_survey_access_and_status

__all__ = ["check_survey_access_and_status"]
