"""Checks the database changes (Alembic) on a real, empty PostgreSQL. Run it from backend/.

For every change, oldest first: apply it, undo it, apply it again. The undo must bring back exactly the structure from
before. At the end, the structure must match the models in the code.
It empties the database, so it refuses any address that isn't a local test database.

Exit code 0: all good. 1: a problem in a change. 2: the check could not run.
Not covered: CHECK rules that are only in the models (Alembic doesn't compare them), and changes that lose data.
"""
import contextlib
import io
import os
import re
import subprocess
import sys
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, make_url, text

# "ADD COLUMN x type NOT NULL" without a default works on an empty table and fails on one with rows.
REQUIRED_COLUMN = re.compile(r"ALTER TABLE (\S+) ADD COLUMN (\S+) (?![^;]*\b(?:DEFAULT|GENERATED|SERIAL|BIGSERIAL)\b)[^;]*\bNOT NULL", re.I)


def stop(code: int, message: str) -> None:
    print(message)
    sys.exit(code)


def structure(url) -> list[str]:
    """The database's structure: one line per part, with the statement it belongs to."""
    out = subprocess.run(["pg_dump", "--schema-only", "--no-owner", "--exclude-table=alembic_version", "-h", url.host,
                          "-p", str(url.port or 5432), "-U", url.username, url.database],
                         capture_output=True, text=True, env={**os.environ, "PGPASSWORD": url.password or ""})
    if out.returncode != 0:
        stop(2, f"pg_dump failed: {out.stderr.strip()}")
    # Lines with a backslash hold a random key; lines with -- are comments.
    lines = [x.strip() for x in out.stdout.splitlines() if x and not x.startswith(("\\", "--"))]
    parts, statement = [], ""
    for line in lines:
        statement = statement or line
        parts.append(line.rstrip(",;") if line == statement else f"{statement.rstrip(' (')}: {line.rstrip(',;')}")
        if line.endswith(";"):
            statement = ""
    # Sorted, because a column that an undo brings back is always the table's last one.
    return sorted(parts)


def difference(before: list[str], after: list[str]) -> str:
    return "\n".join([f"  missing: {x}" for x in before if x not in after] + [f"  left behind: {x}" for x in after if x not in before])


def alembic(name: str, *args, **options) -> str:
    """Run an Alembic command. Its output; an error is raised."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        config = Config("alembic.ini", stdout=out, output_buffer=out)
        getattr(command, name)(config, *args, **options)
    return out.getvalue()


def reason(error: BaseException) -> str:
    return str(error).strip().split("\n(Background")[0][:1500] or type(error).__name__


def changed_after_merge(folder: Path) -> list[str]:
    """Changes that are already on main, but were edited or deleted here."""
    out = subprocess.run(["git", "-c", f"safe.directory={Path.cwd().parent}", "diff", "--name-only", "--no-renames",
                          "--diff-filter=MD", "origin/main", "--", str(folder)], capture_output=True, text=True)
    return [x for x in out.stdout.splitlines() if x.endswith(".py")] if out.returncode == 0 else []


def main() -> None:
    if not Path("alembic.ini").is_file():
        stop(0, "No alembic.ini, so there are no database changes to check.")
    url = make_url(os.environ.get("DATABASE_URL", "postgresql://"))
    if url.host not in ("localhost", "127.0.0.1") or not (url.database or "").endswith("_test"):
        stop(2, "DATABASE_URL must be a local database whose name ends in _test, because this check empties it.")
    sys.path.insert(0, str(Path.cwd()))
    try:
        script = ScriptDirectory.from_config(Config("alembic.ini"))
        heads = script.get_heads()
        if len(heads) > 1:
            stop(1, f"Two changes follow the same one ({', '.join(heads)}). Give one of them the other as down_revision.")
        revisions = [r.revision for r in script.walk_revisions()][::-1]
    except Exception as e:  # noqa: BLE001  (any mistake in a change's file)
        stop(1, f"The changes can't be read: {reason(e)}")
    if edited := changed_after_merge(Path(script.versions)):
        stop(1, "These changes are already on main, and databases that have them won't run them again. "
                f"Put them back, and write a new change: {', '.join(edited)}")

    engine = create_engine(url)
    with engine.begin() as c:
        c.execute(text("DROP SCHEMA public CASCADE"))
        c.execute(text("CREATE SCHEMA public"))
    engine.dispose()

    previous = "base"
    for revision in revisions:
        before = structure(url)
        try:
            step = "can't be applied"
            alembic("upgrade", revision)
            after = structure(url)
            step = "can't be undone"
            alembic("downgrade", previous)
            if (undone := structure(url)) != before:
                stop(1, f"Change {revision}: the undo doesn't bring back the structure from before.\n{difference(before, undone)}")
            step = "can't be applied again after an undo"
            alembic("upgrade", revision)
            if (again := structure(url)) != after:
                stop(1, f"Change {revision}: applying it again gives another structure.\n{difference(after, again)}")
        except Exception as e:  # noqa: BLE001
            stop(1, f"Change {revision} {step}: {reason(e)}")
        with contextlib.suppress(Exception):  # a change that reads data can't be written out as SQL
            if found := REQUIRED_COLUMN.search(alembic("upgrade", f"{previous}:{revision}", sql=True)):
                stop(1, f"Change {revision} adds the required column {found[2]} to {found[1]}. That fails if the table has "
                        "rows. Add it with a server_default, or as nullable, fill it, then make it required.")
        previous = revision
    try:
        alembic("check")
    except Exception as e:  # noqa: BLE001
        stop(1, f"The database changes don't match the models in the code: {reason(e)}")
    print(f"{len(revisions)} database change(s): each one applies, undoes and applies again, and the result matches the models.")


if __name__ == "__main__":
    main()
