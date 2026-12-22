"""Static bearer-token verification for the HTTP transport (one user per deployment)."""

import hmac

from fastmcp.server.auth import AccessToken, TokenVerifier


class SingleTokenVerifier(TokenVerifier):
    """Accepts any of the configured tokens, compared in constant time on bytes.

    A list so more users can be added later without changing the interface.
    """

    def __init__(self, tokens: list[str]) -> None:
        super().__init__()
        self._tokens = [t.encode("utf-8") for t in tokens if t]

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            candidate = token.encode("utf-8")
        except UnicodeEncodeError:  # e.g. a lone surrogate: cannot match any token
            return None
        ok = False
        for t in self._tokens:
            # No short-circuit: every configured token is compared.
            ok = hmac.compare_digest(candidate, t) or ok
        if not ok:
            return None
        return AccessToken(token=token, client_id="owner", scopes=[])
