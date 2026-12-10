"""Application objects shared by every router.

`templates` used to be a local variable of `create_app()`, captured by
closure by the routes. Moving it here is what makes splitting into
modules possible.
"""

import logging
from pathlib import Path

from fastapi.templating import Jinja2Templates

# Templates ship inside the package: locating them relative to this
# file, not to the current directory, is what lets the
# application start from anywhere.
TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"

# Jinja2 template engine shared by every route that renders HTML
templates = Jinja2Templates(directory=TEMPLATES_DIR)
# Do not sort JSON keys (keep the order the templates expect)
templates.env.policies["json.dumps_kwargs"] = {"sort_keys": False}

# Shared logger: we reuse uvicorn's to inherit its format/handlers
logger = logging.getLogger("uvicorn")
logger.level=logging.DEBUG
