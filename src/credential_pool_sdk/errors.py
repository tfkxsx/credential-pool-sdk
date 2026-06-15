class CredentialPoolError(Exception):
    """Base exception for the credential pool SDK."""


class CredentialNotFoundError(CredentialPoolError):
    """Raised when a credential key does not exist."""


class CredentialLeaseError(CredentialPoolError):
    """Raised when lease acquire/release validation fails."""
