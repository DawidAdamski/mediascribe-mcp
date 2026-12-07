"""Error types: configuration problems and errors safe to show to the MCP client."""

from typing import ClassVar


class ConfigError(Exception):
    """Invalid or inconsistent configuration; the server must not start."""


class UserFacingError(Exception):
    """Error whose message is safe to return to the MCP client."""

    code: ClassVar[str] = "error"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class InvalidUrlError(UserFacingError):
    code = "invalid_url"


class InvalidArgumentError(UserFacingError):
    code = "invalid_argument"


class LimitExceededError(UserFacingError):
    code = "limit_exceeded"


class NotAvailableError(UserFacingError):
    code = "not_available"


class BusyError(UserFacingError):
    code = "busy"


class FeatureDisabledError(UserFacingError):
    code = "disabled"


class PathNotAllowedError(UserFacingError):
    code = "path_not_allowed"


class NotCachedError(UserFacingError):
    code = "not_cached"


class TimeoutExceededError(UserFacingError):
    code = "timeout"


class InternalError(UserFacingError):
    """Generic stand-in for an unexpected exception; details go to the log only."""

    code = "internal"

    def __init__(self) -> None:
        super().__init__("Internal error")
