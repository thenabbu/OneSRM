"""scope_sdk — reverse-engineered SRMIST SCOPE client (stdlib only)."""
from .errors import ScopeError, AuthError, ApiError, TransportError
from . import models
__all__ = ["Client", "ScopeError", "AuthError", "ApiError", "TransportError", "models"]
__version__ = "0.2.5"


def __getattr__(name):
    if name == "Client":
        from .client import Client
        return Client
    raise AttributeError(name)
