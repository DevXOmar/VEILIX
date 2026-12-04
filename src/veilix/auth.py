import re
import secrets
from time import time

import jwt
from argon2 import PasswordHasher, Type
from argon2.exceptions import VerificationError

from veilix.control import Control
from veilix.domain import Error
from veilix.policy import Principal

ISSUER = "veilix"
AUDIENCE = "veilix-api"


class Auth:
    def __init__(self, control: Control, signing_key: bytes, ttl: int = 1800) -> None:
        self.control = control
        self.signing_key = signing_key
        self.ttl = ttl
        self.passwords = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=2, type=Type.ID)
        self.dummy = self.passwords.hash(secrets.token_urlsafe(32))

    def create(self, principal: Principal, password: str) -> None:
        if (
            not re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", principal.id)
            or not 12 <= len(password) <= 256
        ):
            raise Error("identity_input_invalid")
        password_hash = self.passwords.hash(password)
        with self.control.connection() as conn:
            result = conn.execute(
                "INSERT OR IGNORE INTO principals VALUES (?,?,?,1)",
                (principal.id, principal.model_dump_json(), password_hash),
            )
            if not result.rowcount:
                raise Error("identity_exists", 409)

    def login(self, username: str, password: str) -> str:
        with self.control.connection() as conn:
            row = conn.execute(
                "SELECT password, enabled FROM principals WHERE id=?", (username,)
            ).fetchone()
        if len(password) > 256:
            raise Error("invalid_credentials", 401)
        try:
            valid = self.passwords.verify(row["password"] if row else self.dummy, password)
        except VerificationError:
            valid = False
        if not valid or row is None or not row["enabled"]:
            raise Error("invalid_credentials", 401)
        issued = int(time())
        expiry = issued + self.ttl
        jti = secrets.token_urlsafe(32)
        with self.control.connection() as conn:
            conn.execute("DELETE FROM sessions WHERE expiry <= ?", (issued,))
            conn.execute("INSERT INTO sessions VALUES (?,?,?)", (jti, username, expiry))
        return jwt.encode(
            {
                "iss": ISSUER,
                "aud": AUDIENCE,
                "jti": jti,
                "sub": username,
                "iat": issued,
                "exp": expiry,
            },
            self.signing_key,
            algorithm="HS256",
        )

    def resolve(self, token: str) -> tuple[Principal, str]:
        if len(token) > 4096:
            raise Error("invalid_session", 401)
        try:
            claims = jwt.decode(
                token,
                self.signing_key,
                algorithms=["HS256"],
                issuer=ISSUER,
                audience=AUDIENCE,
                options={"require": ["jti", "sub", "iat", "exp", "iss", "aud"]},
            )
        except jwt.InvalidTokenError:
            raise Error("invalid_session", 401) from None
        with self.control.connection() as conn:
            row = conn.execute(
                "SELECT p.profile FROM principals p JOIN sessions s ON p.id=s.principal "
                "WHERE s.id=? AND s.expiry>? AND p.id=? AND p.enabled=1",
                (claims["jti"], int(time()), claims["sub"]),
            ).fetchone()
        if row is None:
            raise Error("invalid_session", 401)
        return Principal.model_validate_json(row["profile"]), claims["jti"]

    def logout(self, session_id: str) -> None:
        with self.control.connection() as conn:
            conn.execute("DELETE FROM sessions WHERE id=?", (session_id,))
