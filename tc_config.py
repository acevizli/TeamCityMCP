"""
Per-project TeamCity configuration loader.

Each project keeps a .tc-config.json at its root:
{
  "tc_url": "https://teamcity.dev.kobil.com",
  "project_id": "MyProject_SubProject",
  "default_branch": "main"
}

The MCP server is launched from (or pointed at) a project directory,
and this module resolves the config from there.
"""

import json
import os
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

# Load .env from the directory where this file lives (TCMCP/)
load_dotenv(Path(__file__).parent / ".env")


class TCConfig:
    CONFIG_FILENAME = ".tc-config.json"

    def __init__(self, project_dir: Optional[str] = None):
        self.project_dir = Path(project_dir) if project_dir else Path.cwd()
        self._config = self._load()

    def _load(self) -> dict:
        config_path = self.project_dir / self.CONFIG_FILENAME
        if not config_path.exists():
            # Walk up until we find one or hit root
            for parent in self.project_dir.parents:
                candidate = parent / self.CONFIG_FILENAME
                if candidate.exists():
                    config_path = candidate
                    break
        if config_path.exists():
            with open(config_path) as f:
                return json.load(f)
        return {}

    @property
    def tc_url(self) -> str:
        return self._config.get("tc_url", os.environ.get("TC_URL", "https://teamcity.dev.kobil.com")).rstrip("/")

    @property
    def project_id(self) -> Optional[str]:
        return self._config.get("project_id") or os.environ.get("TC_PROJECT_ID")

    @property
    def default_branch(self) -> str:
        return self._config.get("default_branch", "main")

    @property
    def token(self) -> Optional[str]:
        # Token intentionally NOT stored in .tc-config.json (don't commit secrets)
        return os.environ.get("TC_ACCESS_TOKEN")

    def as_dict(self) -> dict:
        return {
            "tc_url": self.tc_url,
            "project_id": self.project_id,
            "default_branch": self.default_branch,
            "token_set": bool(self.token),
        }
