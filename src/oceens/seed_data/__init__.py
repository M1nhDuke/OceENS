"""Dataset read at startup by `oceens.core.seed`.

This folder used to be called `import/` at the repository root: a name Python
cannot import, `import` being a keyword of the language. The CSVs now
live next to the code that reads them, and `DATA_DIR` locates them relative to
this file rather than to the current directory.
"""

from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent
