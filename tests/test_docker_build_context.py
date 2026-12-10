"""The files the seed reads are part of the Docker build context.

An image started without a volume (Azure App Service, plain `docker run`) only sees
what `.dockerignore` lets through: a seed file excluded there is missing at
every startup, and the seeded survey has nothing to summarise.
"""

from fnmatch import fnmatch
from pathlib import Path

import pytest

from oceens.core.seed import SEEDED_SURVEYS
from oceens.seed_data import DATA_DIR

PROJECT_ROOT = Path(__file__).resolve().parent.parent

SEED_FILES = [DATA_DIR / "Program_list.csv"] + [
    DATA_DIR / survey["answers_file"] for survey in SEEDED_SURVEYS
]


def dockerignore_patterns():
    """The `.dockerignore` rules, without comments or blank lines."""
    lines = (PROJECT_ROOT / ".dockerignore").read_text().splitlines()
    return [line.strip() for line in lines if line.strip() and not line.startswith("#")]


def is_excluded(path, patterns):
    """Is the path, relative to the root, excluded from the build context?

    As Docker does: the last matching rule wins, `!` brings back,
    and excluding a folder excludes everything in it. `fnmatch` lets `*`
    cross `/`, which Docker does not: so the test excludes too much
    rather than not enough.
    """
    parts = path.split("/")
    candidates = ["/".join(parts[: i + 1]) for i in range(len(parts))]
    excluded = False
    for pattern in patterns:
        negated = pattern.startswith("!")
        pattern = pattern.removeprefix("!").strip("/")
        if any(fnmatch(candidate, pattern) for candidate in candidates):
            excluded = not negated
    return excluded


@pytest.mark.parametrize("seed_file", SEED_FILES, ids=lambda path: path.name)
def test_seed_file_is_in_build_context(seed_file):
    assert seed_file.exists()
    relative_path = seed_file.relative_to(PROJECT_ROOT).as_posix()
    assert not is_excluded(relative_path, dockerignore_patterns())
