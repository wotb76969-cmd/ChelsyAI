"""Private clients never follow redirects, including requests to local services."""

from urllib.request import build_opener, ProxyHandler, HTTPRedirectHandler


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def direct():
    return build_opener(ProxyHandler({}), NoRedirect())
