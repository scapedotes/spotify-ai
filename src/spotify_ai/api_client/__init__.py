"""Typed client for the app's own API, generated from its OpenAPI document.

``generated.py`` is produced by ``scripts/generate_api_client.py`` from
``create_app().openapi()`` and checked in.  It is *not* hand-written: the
generator's ``--check`` mode and ``tests/test_api_client.py`` both fail while
the checked-in module has drifted from the app, and the path-set test fails as
soon as a new endpoint exists that the client does not cover.

Usage::

    from spotify_ai.api_client import Client

    with Client("http://localhost:8765") as client:
        response = client.get_api_top_artists(params={"period": 3650})
"""

from spotify_ai.api_client import generated
from spotify_ai.api_client.generated import (
    API_PATHS,
    DEFAULT_BASE_URL,
    OPERATIONS,
    ApiOperation,
    Client,
)

__all__ = [
    "API_PATHS",
    "DEFAULT_BASE_URL",
    "OPERATIONS",
    "ApiOperation",
    "Client",
    "generated",
]
