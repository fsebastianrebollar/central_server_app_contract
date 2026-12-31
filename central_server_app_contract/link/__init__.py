"""Station link: a station on the plant's network takes its users from the
Central and keeps working on the last copy when the Central is not there.

- ``protocol`` — the wire format, shared by the Central and the station
- ``client``   — pair, sync, unlink, the periodic ``LinkSync``, and
                 ``StationChannel`` to call the Central's services
- ``blueprint``— a JSON API for the station's own screen, and
                 ``install_central_link`` to mount it with the sync thread

The Central's side lives in the Central (``/api/link/v1``).
"""

from central_server_app_contract.link.blueprint import (
    create_link_blueprint,
    install_central_link,
)
from central_server_app_contract.link.client import (
    DEFAULT_INTERVAL,
    LinkError,
    LinkState,
    LinkSync,
    ServiceMissing,
    StationChannel,
    SyncResult,
    load_state,
    pair,
    start_link_sync,
    sync,
    unlink,
)

__all__ = [
    "DEFAULT_INTERVAL", "LinkError", "LinkState", "LinkSync", "ServiceMissing",
    "StationChannel", "SyncResult",
    "create_link_blueprint", "install_central_link", "load_state", "pair",
    "start_link_sync", "sync", "unlink",
]
