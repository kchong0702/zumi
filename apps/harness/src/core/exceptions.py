class ServiceException(Exception):
    status_code = 400
    """HTTP status the handler answers with"""

    def __init__(self, message: str) -> None:
        """Keeps the message the client gets back as the response detail"""
        super().__init__(message)
        self.message = message


class NotFound(ServiceException):
    status_code = 404
    """The requested thing does not exist"""


class Conflict(ServiceException):
    status_code = 409
    """The request clashes with what is already stored"""


class InvalidInput(ServiceException):
    status_code = 422
    """Well-formed input that breaks a rule the schema cannot express"""


class ServiceUnavailable(ServiceException):
    status_code = 503
    """A service the request needs is unreachable or not configured"""
