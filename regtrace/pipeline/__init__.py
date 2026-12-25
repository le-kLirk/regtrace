"""The 8-step pipeline. Each file is owned by one member (see the owner line at the top of each file)."""
import os

from regtrace.config import settings


def repo_path(full_name: str) -> str:
    """Where the local copy of a student repository lives, e.g. data/repos/student__library-app."""
    return os.path.join(settings.repos_dir, full_name.replace("/", "__"))
