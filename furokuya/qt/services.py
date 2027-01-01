"""The objects the old window builds before it draws anything.

Nothing here starts a scan or the listener for the pad.
"""

from dataclasses import dataclass
from typing import Optional

from furokuya.config_manager import ConfigManager
from furokuya.cover_art_manager import CoverArtManager
from furokuya.ipc_service import FurokuyaService
from furokuya.non_steam_manager import NonSteamManager
from furokuya.steamgriddb_client import SteamGridDBClient


@dataclass
class Services:
    config_manager: ConfigManager
    service: FurokuyaService
    cover_manager: CoverArtManager
    steamgriddb_client: SteamGridDBClient
    non_steam_manager: NonSteamManager


def build(config_manager: Optional[ConfigManager] = None) -> Services:
    """The same objects, in the same order, as the old window's constructor."""
    config = config_manager or ConfigManager()
    service = FurokuyaService(config_manager=config)
    cover_manager = CoverArtManager(art_settings=lambda: config.config)
    steamgriddb_client = SteamGridDBClient(api_key=config.config.get("steamgriddb_api_key", ""))
    cover_manager.steamgriddb_client = steamgriddb_client
    non_steam_manager = NonSteamManager(
        steam_root=service.steam_scanner.get_steam_root(),
        vndb_scanner=service.vndb_scanner,
        cover_manager=cover_manager,
        config_manager=config,
    )
    return Services(config, service, cover_manager, steamgriddb_client, non_steam_manager)
