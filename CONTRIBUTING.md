# Working on AQDA

AQDA is a Python backend (FastAPI, SQLite) that serves a React frontend. The built frontend
is committed in `aqda/frontend/dist/`, so the backend runs without Node.

## Setup

Python 3.11 or newer and, for frontend work, Node (built with version 22).

From the root of a fresh clone:

```bash
python3 -m venv ~/venvs/aqda
~/venvs/aqda/bin/pip install -e ".[dev]"
npm --prefix aqda/frontend ci --legacy-peer-deps
```

## Running

All commands are run from the root of the repository.

```bash
~/venvs/aqda/bin/python -m aqda             # the app at http://127.0.0.1:8765
```

For frontend work, run the backend for development and the Vite server beside it:

```bash
AQDA_DEV=1 ~/venvs/aqda/bin/python -m aqda --no-browser
npm --prefix aqda/frontend run dev          # http://localhost:5173, passes /api on to :8765
```

`AQDA_DEV=1` is required: AQDA refuses requests that change data unless they come from its
own address, and accepts the Vite server's address (port 5173) only when started this way.
Without it, every save from the Vite page fails with 403.

AQDA keeps its data in `~/.aqda/`. To develop against other data, set `AQDA_DATA_DIR` to an
empty folder.

## Checks

```bash
~/venvs/aqda/bin/pytest -q                  # backend tests, on temporary databases
~/venvs/aqda/bin/ruff check aqda/ tests/    # Python lint (line length 100)
npm --prefix aqda/frontend run lint         # ESLint
npm --prefix aqda/frontend run build        # type check and build into aqda/frontend/dist/
```

Commit the rebuilt `aqda/frontend/dist/` together with a frontend change.
