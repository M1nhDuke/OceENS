#!/bin/bash

cd /home/mde-admin/OceENS

# uv creates .venv and installs the project and its dependencies in it, at the
# lock's versions. Idempotent: with nothing changed, the command does nothing.
uv sync --frozen

# Both processes are started by their installed entry points
# (`oceens`, `oceens-summaries`), and recognised in the process table by
# the path of those same entry points.
if pgrep -f "bin/oceens$" > /dev/null; then
	echo "Website already launched"
else
	echo "Launching Website with screen"
	screen -d -m bash -c "PYTHONUNBUFFERED=1 uv run oceens 2> >(tee -a app.error) | tee -a app.log"
fi

if pgrep -f "bin/oceens-summaries$" > /dev/null; then
	echo "Summaries generator already launched"
else
	echo "Launching Summaries generator with screen"
	screen -d -m bash -c "PYTHONUNBUFFERED=1 uv run oceens-summaries 2> >(tee -a summaries.error) | tee -a summaries.log"
fi
