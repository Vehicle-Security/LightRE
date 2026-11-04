"""Runtime assets and external tool locations in both editable and wheel installs."""

import os
import shlex
import sys
from pathlib import Path

SOURCE_DIR = Path(__file__).resolve().parent.parent  # src/utils/paths.py → src/
# Runtime resources still belong to lightre when this helper lives in utils.
PACKAGE_DIR = SOURCE_DIR / 'lightre'
_candidate = SOURCE_DIR.parent
REPOSITORY_DIR = _candidate if SOURCE_DIR.name == 'src' and (_candidate / 'pyproject.toml').is_file() else None
# Compatibility for existing workspace guards and repository-only examples.
PROJECT_DIR = REPOSITORY_DIR or PACKAGE_DIR
_default_tools = (REPOSITORY_DIR / 'tools'
                  if REPOSITORY_DIR else Path.home() / '.local/lightre/tools')
TOOLS_DIR = Path(os.environ.get('LIGHTRE_TOOLS_DIR', _default_tools)).expanduser().resolve()
CLANG_FORMAT = PACKAGE_DIR / 'resources/clang-format'


def python_command(module):
    """A shell-safe command for generated instructions, using this installation."""
    return shlex.join([sys.executable, '-m', module])
