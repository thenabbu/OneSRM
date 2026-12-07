class ScopeError(Exception):
    """Base error for the SCOPE SDK."""

class AuthError(ScopeError):
    """Credentials rejected, or the session could not be established."""

class ApiError(ScopeError):
    """Server answered, but with Status=Error."""
    def __init__(self, message, method=None, payload=None):
        super().__init__(message)
        self.message, self.method, self.payload = message, method, payload

class TransportError(ScopeError):
    """Network or protocol failure (bad ciphertext, HTTP error)."""
