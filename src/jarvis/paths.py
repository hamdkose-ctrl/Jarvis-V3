"""Local profile locations; resolving paths never creates files or directories."""

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ProfilePaths:
    root: Path

    def __post_init__(self) -> None:
        if not self.root.is_absolute():
            raise ValueError("Profile root must be an absolute path")

    @property
    def config_file(self) -> Path:
        return self.root / "config.toml"

    @property
    def data_dir(self) -> Path:
        return self.root / "data"

    @property
    def log_dir(self) -> Path:
        return self.root / "logs"


def development_profile() -> ProfilePaths:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        raise RuntimeError("LOCALAPPDATA is not available")
    return ProfilePaths(Path(local_app_data) / "Jarvis-V3" / "development" / "profiles" / "default")
