from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict

from dotenv import load_dotenv


def _find_project_root() -> tuple[Path, bool]:
    """Return (root_dir, is_local_checkout)."""
    env_dir = os.environ.get("AUDIT_PROJECT_DIR")
    if env_dir:
        return Path(env_dir).expanduser().resolve(), True
    here = Path(__file__).resolve()
    for parent in [here.parent, *here.parents]:
        if (parent / "pyproject.toml").exists():
            return parent, True
    # Running from installed wheel / uvx cache -> store state under user home
    home_dir = (Path.home() / ".discord-qa-auditor").resolve()
    return home_dir, False


@dataclass
class Settings:
    project_root: Path
    gateway_url: str
    gateway_token: str
    guild_id: str
    channels: Dict[str, str] = field(default_factory=dict)
    timezone_offset: int = 8
    is_local_checkout: bool = True
    data_dir: Path = field(init=False)
    db_path: Path = field(init=False)
    reports_dir: Path = field(init=False)

    def __post_init__(self) -> None:
        self.gateway_url = self.gateway_url.rstrip("/")
        data_env = os.environ.get("AUDIT_DATA_DIR")
        reports_env = os.environ.get("AUDIT_REPORTS_DIR")
        self.data_dir = (
            Path(data_env).expanduser().resolve()
            if data_env
            else (self.project_root / "data")
        )
        self.reports_dir = (
            Path(reports_env).expanduser().resolve()
            if reports_env
            else (self.project_root / "reports")
        )
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.reports_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "audit_cache.db"

    @property
    def default_channel_ids(self) -> list[str]:
        return list(self.channels.keys())

    def channel_name(self, channel_id: str, fallback: str | None = None) -> str:
        if channel_id in self.channels:
            return self.channels[channel_id]
        if fallback:
            return fallback
        return f"#{channel_id}"

    def discord_jump_url(self, channel_id: str, message_id: str) -> str:
        gid = self.guild_id or "@me"
        return f"https://discord.com/channels/{gid}/{channel_id}/{message_id}"


def load_settings() -> Settings:
    project_root, is_local = _find_project_root()
    for candidate_env in (
        project_root / ".env",
        Path.cwd() / ".env",
        Path.home() / ".discord-qa-auditor" / ".env",
    ):
        if candidate_env.exists():
            load_dotenv(candidate_env, override=False)
            break

    gateway_url = os.environ.get("DISCORD_GATEWAY_URL", "").strip()
    gateway_token = os.environ.get("DISCORD_GATEWAY_TOKEN", "").strip()
    guild_id = os.environ.get("DISCORD_GUILD_ID", "").strip()

    channels: Dict[str, str] = {}
    raw_channels = os.environ.get("DISCORD_CHANNELS", "").strip()
    if raw_channels:
        try:
            parsed = json.loads(raw_channels)
            if isinstance(parsed, dict) and parsed:
                channels = {str(k).strip(): str(v).strip() for k, v in parsed.items()}
            elif isinstance(parsed, list) and parsed:
                channels = {str(c).strip(): f"频道-{str(c).strip()[-4:]}" for c in parsed}
        except json.JSONDecodeError:
            parts = [p.strip() for p in raw_channels.split(",") if p.strip()]
            if parts:
                channels = {p: f"频道-{p[-4:]}" for p in parts}

    try:
        tz_offset = int(os.environ.get("AUDIT_TIMEZONE_OFFSET", "8"))
    except ValueError:
        tz_offset = 8

    return Settings(
        project_root=project_root,
        gateway_url=gateway_url,
        gateway_token=gateway_token,
        guild_id=guild_id,
        channels=channels,
        timezone_offset=tz_offset,
        is_local_checkout=is_local,
    )
