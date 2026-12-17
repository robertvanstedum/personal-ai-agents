"""Wire contract for the Dev portal's narrow CoS history bridge."""
from urllib.parse import urlsplit

FLAG = "MINIMOI_NATIVE_REVIEW"
AUDIENCE = "cos-native-review"
HEADER = "X-Native-Review-Assertion"
ACCESS_PATH = "/internal/cos/v1/native-review/access"
RETURN_PATH = "/internal/cos/v1/native-review/return"
KEY_ENV = "MINIMOI_NATIVE_REVIEW_KEY_FILE"
OWNER_ENV = "MINIMOI_NATIVE_REVIEW_OWNER_ID"
THREAD_ENV = "MINIMOI_NATIVE_REVIEW_COS_THREAD"
MAX_BODY = 54000


def enabled(environ):
    return environ.get(FLAG) == "1" and environ.get("MINIMOI_ENV") == "dev"


def cos_origin(value):
    """Deployment pins a transport origin; requests never supply it."""
    parts = urlsplit(value)
    if (parts.scheme not in {"http", "https"} or not parts.hostname
            or parts.username or parts.password or parts.path not in {"", "/"}
            or parts.query or parts.fragment):
        raise ValueError("Expected a fixed CoS origin")
    return value.rstrip("/")
