"""Bounded, non-content diagnostics. Never persist exception messages or HTTP bodies."""
from .registry import Denied, Uncertain

class ChildExitError(Exception):
    def __init__(self, returncode):
        self.returncode = returncode

SAFE_TYPES = {'TimeoutError', 'ConnectionError', 'APITimeoutError', 'APIConnectionError',
              'HttpError', 'HTTPError', 'RateLimitError', 'InternalServerError',
              'ChildExitError', 'RuntimeError', 'ValueError', 'OSError', 'JobPause',
              'Denied', 'Uncertain', 'PermissionUncertain', 'MissingGrant'}

def diagnostic(exc):
    kind = type(exc).__name__
    result = {'type': kind if kind in SAFE_TYPES else 'UnhandledError'}
    status = getattr(getattr(exc, 'resp', None), 'status', None)
    if status is None: status = getattr(exc, 'status_code', None)
    if type(status) is int and 100 <= status <= 599: result['http_status'] = status
    if isinstance(exc, ChildExitError) and type(exc.returncode) is int:
        result['exit_code'] = exc.returncode
    return result

def transient(exc):
    if isinstance(exc, (Denied, Uncertain)): return False
    info = diagnostic(exc)
    return (isinstance(exc, (TimeoutError, ConnectionError))
            or type(exc).__name__ in {'APITimeoutError', 'APIConnectionError'}
            or info.get('http_status') in {408, 429, 500, 502, 503, 504})

def public_detail(error):
    parts = []
    if error.get('type') in SAFE_TYPES: parts.append(error['type'])
    status = error.get('http_status')
    if type(status) is int and 100 <= status <= 599: parts.append('HTTP ' + str(status))
    code = error.get('exit_code')
    if type(code) is int and -255 <= code <= 255: parts.append('worker exit ' + str(code))
    return '; '.join(parts)
