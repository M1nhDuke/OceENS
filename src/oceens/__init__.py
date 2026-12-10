"""OceENS: the application and its tools, under one importable package.

All the application code lives under this package — `oceens.core`, `oceens.models`,
`oceens.routers`, `oceens.services` — and the files that go with it
(Jinja templates, static files, seed CSVs) ship with it. An
import therefore no longer depends on the current directory: the application starts
from anywhere once the package is installed.
"""
