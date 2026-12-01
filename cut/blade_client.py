from contextlib import closing
from http.client import HTTPConnection
import json
from urllib.parse import urlsplit

from workshop_values import canonical_json, conflict


class BladeUnavailable(Exception):
    """The blade cannot answer right now; the operation stays recoverable."""


class ChannelRejected(Exception):
    def __init__(self, message):
        super().__init__(message)


def _split_address(blade_url):
    parts = urlsplit(blade_url)
    if parts.scheme != 'http' or parts.hostname not in ('127.0.0.1', 'localhost') or not parts.port:
        raise ValueError('The blade endpoint must be a local loopback HTTP URL')
    return parts.hostname, parts.port


class BladeClient:
    def __init__(self, blade_url, timeout=8, strike_timeout=2.5):
        self.host, self.port = _split_address(blade_url)
        self.timeout = timeout
        self.strike_timeout = strike_timeout

    def _call(self, path, body=None, timeout=None):
        try:
            with closing(HTTPConnection(self.host, self.port,
                                        timeout=self.timeout if timeout is None else timeout)) as conn:
                if body is None:
                    conn.request('GET', path)
                else:
                    conn.request('POST', path, canonical_json(body),
                                 {'Content-Type': 'application/json'})
                with conn.getresponse() as response:
                    raw = response.read()
                    data = None if not raw else json.loads(raw.decode('utf-8'))
                    return response.status, data
        except (OSError, ValueError) as exc:
            raise BladeUnavailable(str(exc)) from exc

    def read_state(self):
        status, data = self._call('/state')
        if status != 200:
            raise BladeUnavailable(f'blade state returned {status}')
        sequence = data.get('sequence')
        if type(sequence) is not int:
            raise BladeUnavailable('blade state is malformed')
        return data

    def strike(self, channel, placement):
        # A dropped connection or a held reply both mean the blade outcome is
        # unknown: the durable pending row is reconciled later, never re-struck.
        try:
            status, data = self._call('/strike', {'channel': channel, 'placement': placement},
                                      timeout=self.strike_timeout)
        except BladeUnavailable:
            raise BladeUnavailable('the blade strike reply was lost')
        if status == 409:
            raise ChannelRejected(data.get('message', 'The blade rejected this channel'))
        if status != 200:
            raise BladeUnavailable(f'blade strike returned {status}')
        return data

    def close_channel(self, channel, mode):
        try:
            status, data = self._call('/close-channel', {'channel': channel, 'mode': mode})
        except BladeUnavailable:
            raise BladeUnavailable('the blade close-channel reply was lost')
        if status == 409:
            raise conflict(data.get('message', 'The channel is already closed under another mode'))
        if status != 200:
            raise BladeUnavailable(f'blade close-channel returned {status}')
        return data
