from contextlib import contextmanager
from urllib.parse import urljoin, urlsplit

import requests


class SourceError(Exception):
    """The last successful result stays usable when a source cannot be checked."""


def https_url(value):
    if not isinstance(value, str) or any(c.isspace() or ord(c) < 32 for c in value) or '\\' in value:
        raise SourceError('Invalid HTTPS URL')
    try:
        parts = urlsplit(value)
        if (parts.scheme != 'https' or not parts.hostname or parts.username is not None
                or parts.password is not None or parts.port not in (None, 443)):
            raise SourceError('An HTTPS URL without credentials or a custom port is required')
    except ValueError as error:
        raise SourceError('Invalid HTTPS URL') from error
    return parts


@contextmanager
def request(url, *, headers=None, hosts=None, redirects=4, timeout=(5, 12), session=None, follow_redirects=True):
    owned = session is None
    if owned:
        session = requests.Session()
        session.trust_env = False
    try:
        for _ in range(redirects + 1):
            parts = https_url(url)
            if hosts is not None and parts.hostname not in hosts:
                raise SourceError('Redirect to an unexpected host')
            # This is also checked on redirects when another caller allows them.
            outgoing = {k: v for k, v in (headers or {}).items()
                        if k.lower() != 'authorization' or parts.hostname == 'api.github.com'}
            with session.get(url, headers=outgoing, allow_redirects=False, stream=True, timeout=timeout) as response:
                if not follow_redirects or response.status_code not in (301, 302, 303, 307, 308):
                    yield response
                    return
                location = response.headers.get('Location')
                if not location:
                    raise SourceError('HTTP redirect has no location')
                url = urljoin(url, location)
        raise SourceError('Too many HTTP redirects')
    except requests.RequestException as error:
        raise SourceError(type(error).__name__) from error
    finally:
        if owned:
            session.close()


def bounded_body(response, limit):
    data = bytearray()
    for chunk in response.iter_content(65536):
        data.extend(chunk)
        if len(data) > limit:
            raise SourceError('Source response exceeded its size limit')
    return bytes(data)
