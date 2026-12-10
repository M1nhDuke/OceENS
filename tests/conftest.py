"""Shared test configuration, applied before any import of the code.

`oceens.core.database` creates its SQLite engine at import time, in
`LOCAL_DATABASE_DIR`: we point it at a temporary folder, so that a test
never touches the development database.

Importing a module of `oceens.core` imports `oceens.core.auth`, which stops the
process without Entra credentials: the tests run with `AUTH_MODE=dev`.
"""

import os
import tempfile

os.environ["LOCAL_DATABASE_DIR"] = tempfile.mkdtemp(prefix="oceens-tests-")
os.environ["AUTH_MODE"] = "dev"
