from pathlib import Path

from alembic import command
from alembic.config import Config


def migrate(revision="head", downgrade=False):
    config = Config(str(Path(__file__).resolve().parents[3] / "alembic.ini"))
    (command.downgrade if downgrade else command.upgrade)(config, revision)
