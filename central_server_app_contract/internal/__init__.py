"""Internal API: the services of one Central call each other (contract 1.9).

Private, separate from the public ``/api/v<N>``: it lives under
``/internal/v1``, the Central's proxy never forwards it, and there are no
tokens — the Central gives every service it launches the plant's internal
secret and the contract signs and checks every call.

- ``protocol`` — the signed header, shared by both sides
- ``server``   — ``InternalBlueprint`` + ``install_internal_api`` (callee)
- ``client``   — ``get``/``post``/…, ``services``, ``catalog`` (caller)
"""

from central_server_app_contract.internal.client import (
    InternalClient,
    InternalError,
    Response,
    ServiceUnavailable,
    catalog,
    default_client,
    delete,
    get,
    patch,
    post,
    put,
    request,
    reset_default_client,
    services,
)
from central_server_app_contract.internal.protocol import (
    CENTRAL,
    CENTRAL_URL_ENV,
    HEADER,
    PREFIX,
    SECRET_ENV,
    SERVICE_NAME_ENV,
)
from central_server_app_contract.internal.server import (
    InternalBlueprint,
    caller,
    install_internal_api,
)

__all__ = [
    "CENTRAL", "CENTRAL_URL_ENV", "HEADER", "PREFIX", "SECRET_ENV",
    "SERVICE_NAME_ENV",
    "InternalBlueprint", "InternalClient", "InternalError", "Response",
    "ServiceUnavailable", "caller", "catalog", "default_client", "delete",
    "get", "install_internal_api", "patch", "post", "put", "request",
    "reset_default_client", "services",
]
