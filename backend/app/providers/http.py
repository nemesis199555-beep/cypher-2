"""HTTP transport helpers for model providers."""
from urllib.request import HTTPRedirectHandler, build_opener


class _RejectRedirects(HTTPRedirectHandler):
    """Never forward authenticated provider requests to a redirect target."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def safe_urlopen(request, *, timeout):
    """Open an HTTP request without following redirects."""
    opener = build_opener(_RejectRedirects())
    return opener.open(request, timeout=timeout)
