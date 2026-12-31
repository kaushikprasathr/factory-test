"""The template's database check, on a small app with planted mistakes. In the real container, with PostgreSQL."""
import shutil
import subprocess

import pytest
from test_app_template import TEMPLATE, S, write
from test_docker import pytestmark  # noqa: F401  (needs Docker)

import factory_run as f

CHECK = next(c for c in S.checks if c.key == "database_check")
MODELS = "backend/app/models.py"
SYSTEMS = "backend/alembic/versions/0002_systems.py"
NEW = "backend/alembic/versions/0003_new.py"


def change(up, down, revision="0003", previous='"0002"'):
    return (f'import sqlalchemy as sa\nfrom alembic import op\n\nrevision = "{revision}"\ndown_revision = {previous}\n\n\n'
            f"def upgrade():\n    {up}\n\n\ndef downgrade():\n    {down}\n")


APP = {
    "backend/app/__init__.py": "",
    MODELS: '''from sqlalchemy import ForeignKey, Index, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Tenant(Base):
    __tablename__ = "tenants"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))


class System(Base):
    __tablename__ = "systems"
    __table_args__ = (Index("ix_systems_tenant", "tenant_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"))
    name: Mapped[str] = mapped_column(String(100))
    risk: Mapped[str] = mapped_column(String(10), server_default="low")
''',
    "backend/alembic.ini": "[alembic]\nscript_location = alembic\nprepend_sys_path = .\npath_separator = os\n",
    "backend/alembic/env.py": '''import os

from alembic import context
from sqlalchemy import create_engine

from app.models import Base

options = {"target_metadata": Base.metadata, "compare_server_default": True}
if context.is_offline_mode():
    context.configure(url=os.environ["DATABASE_URL"], literal_binds=True, **options)
    with context.begin_transaction():
        context.run_migrations()
else:
    with create_engine(os.environ["DATABASE_URL"]).connect() as connection:
        context.configure(connection=connection, **options)
        with context.begin_transaction():
            context.run_migrations()
''',
    "backend/alembic/versions/0001_tenants.py": change(
        'op.create_table("tenants", sa.Column("id", sa.Integer, primary_key=True), sa.Column("name", sa.String(100), nullable=False))',
        'op.drop_table("tenants")', "0001", None),
    SYSTEMS: change('''op.create_table("systems", sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("tenant_id", sa.Integer, sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("risk", sa.String(10), nullable=False, server_default="low"))
    op.create_index("ix_systems_tenant", "systems", ["tenant_id"])''', 'op.drop_table("systems")', "0002", '"0001"'),
}
NOTE = '    note: Mapped[str | None] = mapped_column(String(200))\n'
ADD_NOTE = 'op.add_column("systems", sa.Column("note", sa.String(200)))'
DROP_NOTE = 'op.drop_column("systems", "note")'


@pytest.fixture(scope="module")
def started(tmp_path_factory):
    repo = tmp_path_factory.mktemp("db") / "repo"
    shutil.copytree(TEMPLATE, repo, ignore=shutil.ignore_patterns("node_modules", ".venv"))
    write(repo, APP)
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "main"], check=True)
    subprocess.run([*git, "update-ref", "refs/remotes/origin/main", "HEAD"], check=True)
    subprocess.run(["chmod", "-R", "a+rwX", str(repo)], check=True)
    f.start_checks(repo, S)
    yield repo
    subprocess.run(["docker", "rm", "-f", f.CHECKS_CONTAINER], capture_output=True)


@pytest.fixture
def app(started):
    yield started
    write(started, APP)
    for path in (started / "backend/alembic/versions").glob("0003*.py"):
        path.unlink()


def run(repo):
    result = f.run_check(repo, CHECK, S)
    return result["ok"], result["output"]


@pytest.mark.parametrize("files", [
    pytest.param({}, id="as-it-is"),
    pytest.param({MODELS: APP[MODELS] + NOTE, NEW: change(ADD_NOTE, DROP_NOTE)}, id="new-column"),
    # The undo brings the column back in last place, which is fine.
    pytest.param({MODELS: APP[MODELS].replace("    name: Mapped[str] = mapped_column(String(100))\n    risk", "    risk"),
                  NEW: change('op.drop_column("systems", "name")',
                              'op.add_column("systems", sa.Column("name", sa.String(100), nullable=False))')}, id="column-removed"),
    pytest.param({MODELS: APP[MODELS] + NOTE.replace(" | None", ""),
                  NEW: change('op.add_column("systems", sa.Column("note", sa.String(200), nullable=False, server_default="x"))\n'
                              '    op.alter_column("systems", "note", server_default=None)', DROP_NOTE)}, id="required-with-default"),
])
def test_good_changes_pass(app, files):
    write(app, files)
    ok, output = run(app)
    assert ok and "the result matches the models" in output, output


@pytest.mark.parametrize("files, message", [
    pytest.param({MODELS: APP[MODELS] + NOTE}, "don't match the models", id="change-forgotten"),
    pytest.param({NEW: change("pass", "pass"), NEW.replace("new", "other"): change("pass", "pass", "0003b")},
                 "Two changes follow the same one", id="two-changes-clash"),
    pytest.param({NEW: change('op.execute("ALTER TABLE systemz ADD x int")', "pass")}, "0003 can't be applied", id="fails"),
    pytest.param({MODELS: APP[MODELS] + NOTE, NEW: change(ADD_NOTE, "pass")}, "left behind: CREATE TABLE public.systems: note",
                 id="undo-empty"),
    pytest.param({MODELS: APP[MODELS] + NOTE, NEW: change(ADD_NOTE, 'op.drop_column("systems", "x")')}, "0003 can't be undone",
                 id="undo-wrong"),
    pytest.param({MODELS: APP[MODELS] + NOTE.replace(" | None", ""),
                  NEW: change('op.add_column("systems", sa.Column("note", sa.String(200), nullable=False))', DROP_NOTE)},
                 "adds the required column note to systems", id="required-column"),
    pytest.param({SYSTEMS: APP[SYSTEMS] + "\n# edited\n"}, "already on main", id="old-change-edited"),
])
def test_mistakes_are_caught(app, files, message):
    write(app, files)
    ok, output = run(app)
    assert not ok and message in output, output


def test_it_never_empties_another_database(app):
    for address in ("postgresql+psycopg://a:b@db.example.com/app_test", "postgresql+psycopg://a:b@localhost/app"):
        out = subprocess.run(["docker", "exec", "-e", f"DATABASE_URL={address}", f.CHECKS_CONTAINER, *CHECK.command.words],
                             capture_output=True, text=True)
        assert out.returncode == 2 and "because this check empties it" in out.stdout
