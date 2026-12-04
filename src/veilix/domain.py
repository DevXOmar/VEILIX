import json
from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class Tag(StrEnum):
    PII = "PII_HIGH"
    FINANCIAL = "FINANCIAL_CONFIDENTIAL"
    PUBLIC = "PUBLIC"
    UNKNOWN = "UNKNOWN"


class Kind(StrEnum):
    NAME = "name"
    ADDRESS = "address"
    DATE_OF_BIRTH = "date_of_birth"
    EMAIL = "email"
    PHONE = "phone"
    AADHAAR = "aadhaar"
    PAN = "pan"
    UPI = "upi"
    ACCOUNT = "account"
    CARD = "card"
    IFSC = "ifsc"
    MONEY = "money"
    PERSON_KEY = "person_key"
    STRUCTURAL = "structural"
    FREE_TEXT = "free_text"
    OTHER = "other"


class Action(StrEnum):
    ALLOW = "ALLOW"
    REDACT = "REDACT"
    PARTIAL = "PARTIAL_MASK"
    HASH = "HASH"
    DENY = "DENY"


class Role(StrEnum):
    SUPPORT = "SUPPORT"
    ANALYST = "ANALYST"
    AUDITOR = "AUDITOR"
    DBA = "DBA"


class Error(Exception):
    """Only fixed application reason codes may be supplied."""

    def __init__(self, code: str, status: int = 400) -> None:
        self.code = code
        self.status = status
        super().__init__(code)


def canonical(value: object) -> str:
    return json.dumps(
        value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    )
