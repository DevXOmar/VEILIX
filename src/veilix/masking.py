import hashlib
import hmac
import re
import unicodedata

from veilix.db.source import Scalar
from veilix.discovery import digits
from veilix.domain import Action, Error, Kind, canonical

REDACTED = "REDACTED"


def partial(value: Scalar, kind: Kind) -> str:
    if not isinstance(value, str):
        return REDACTED
    if kind == Kind.NAME:
        name = unicodedata.normalize("NFKC", value).strip()
        return name[0] + "***" if len(name) >= 2 and name[0].isalpha() else REDACTED
    number = digits(value)
    if kind == Kind.CARD and re.fullmatch(r"[0-9]{13,19}", number):
        return number[:4] + "*" * (len(number) - 8) + number[-4:]
    if kind == Kind.PHONE and re.fullmatch(r"\+?[0-9]{8,15}", number):
        return "******" + number[-4:]
    return REDACTED


def mask(
    value: Scalar,
    action: Action,
    kind: Kind,
    *,
    key: bytes,
    version: str,
    scope: tuple[str, ...],
) -> Scalar:
    if action == Action.DENY:
        raise Error("disclosure_denied", 403)
    if action == Action.REDACT:
        return REDACTED
    if value is None or action == Action.ALLOW:
        return value
    if action == Action.PARTIAL:
        return partial(value, kind)
    payload = canonical(["veilix:mask", version, *scope, value]).encode()
    return f"v{version}_" + hmac.new(key, payload, hashlib.sha256).hexdigest()
