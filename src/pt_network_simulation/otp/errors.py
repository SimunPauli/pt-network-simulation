"""Errors raised by the OTP client.

``OtpTimeoutError`` and ``OtpConnectionError`` subclass the builtin ``TimeoutError`` and
``ConnectionError``, so callers that already catch those keep working.
"""


class OtpError(Exception):
    """Base class for every error this package raises about an OTP request."""


class OtpConnectionError(OtpError, ConnectionError):
    """OTP could not be reached (DNS, refused connection, TLS, ...)."""


class OtpTimeoutError(OtpError, TimeoutError):
    """The request exceeded its timeout."""


class OtpResponseError(OtpError):
    """OTP answered with a non-200 status, a body that is not JSON, or an error payload.

    ``status_code`` is None when there was no usable HTTP response, ``body`` holds a
    short excerpt (never the whole page) so a 200 carrying an HTML error page is readable.
    """

    def __init__(self, message, *, url=None, status_code=None, body=None):
        super().__init__(message)
        self.url = url
        self.status_code = status_code
        self.body = body
