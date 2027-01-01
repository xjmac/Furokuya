"""What the window's library lists for a service, without opening a window."""

from functools import partial
from types import SimpleNamespace

from furokuya.qt.library import Library


def listed(service) -> dict:
    """Scan the patches, then the games of the service's Steam, as the window does."""
    service.repo.refresh_patches()
    found = {**service.steam_scanner.get_owned_games(), **service.steam_scanner.get_installed_games()}
    host = SimpleNamespace(
        service=service, config_manager=service.config_manager, repo=service.repo, vndb_scanner=service.vndb_scanner,
        non_steam_manager=SimpleNamespace(match_vn_metadata=lambda _name: {}), _status_stamps={},
    )
    view = SimpleNamespace(host=host, read_cover=lambda _app_id: None, search_text=Library.search_text)
    view.compute_status = partial(Library.compute_status, view)
    return Library.build_supported(view, {str(app_id): dict(game) for app_id, game in found.items()})
