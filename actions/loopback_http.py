"""HTTP connections that carry private data to this machine only."""
from urllib.parse import urlsplit
import urllib.request


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


def open_loopback(request, *, timeout):
    address = urlsplit(request.full_url)
    if address.scheme != "http" or address.hostname != "127.0.0.1" or address.username or address.password:
        raise ValueError("O serviço precisa estar no endereço local 127.0.0.1.")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    return opener.open(request, timeout=timeout)
