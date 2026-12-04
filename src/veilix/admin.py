import argparse
import getpass
import json
import os
import secrets
from pathlib import Path

from veilix.auth import Auth
from veilix.config import Settings
from veilix.control import Control
from veilix.domain import Error, Role
from veilix.policy import Principal

PURPOSES = {
    Role.SUPPORT: "customer-support",
    Role.ANALYST: "portfolio-analysis",
    Role.AUDITOR: "audit-case",
    Role.DBA: "operations",
}
DEMO_PERMISSIONS = {
    Role.SUPPORT: (),
    Role.ANALYST: (),
    Role.AUDITOR: ("audit:read",),
    Role.DBA: ("audit:read", "catalogue:manage", "policy:manage", "benchmark:run"),
}


def demo_identities(auth: Auth, source_ids: tuple[str, ...], destination: Path) -> None:
    credentials = {role.value.lower(): secrets.token_urlsafe(24) for role in Role}
    # Store generated credentials in an owner-only file, without displaying them in logs.
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    with os.fdopen(os.open(destination, flags, 0o600), "w") as file:
        json.dump(credentials, file, indent=2)
    for role in Role:
        name = role.value.lower()
        auth.create(
            Principal(
                id=name,
                role=role,
                purpose=PURPOSES[role],
                sources=source_ids,
                customer_id=1 if role == Role.SUPPORT else None,
                permissions=DEMO_PERMISSIONS[role],
            ),
            credentials[name],
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="Trusted local identity provisioning")
    commands = parser.add_subparsers(dest="command", required=True)
    demo = commands.add_parser("demo-identities")
    demo.add_argument("credentials", type=Path)
    identity = commands.add_parser("identity")
    identity.add_argument("username")
    identity.add_argument("role", type=Role, choices=list(Role))
    identity.add_argument("--source", action="append", required=True)
    identity.add_argument("--permission", action="append", default=[])
    identity.add_argument("--customer", type=int)
    identity.add_argument("--purpose", default="operations")
    args = parser.parse_args()
    try:
        settings = Settings()
        key, *_ = settings.require_keys()
        source_ids = tuple(source.id for source in settings.sources)
        if args.command == "demo-identities" and (not settings.demo or not source_ids):
            raise Error("demo_mode_requires_configured_synthetic_sources")
        control = Control(settings.control_path)
        control.initialize()
        auth = Auth(control, key, settings.token_seconds)
        if args.command == "demo-identities":
            demo_identities(auth, source_ids, args.credentials)
        else:
            if not set(args.source) <= set(source_ids):
                raise Error("unknown_source")
            if args.role == Role.SUPPORT and args.customer is None:
                raise Error("customer_scope_required")
            password = getpass.getpass("Password: ")
            if password != getpass.getpass("Confirm password: "):
                raise Error("password_confirmation_failed")
            auth.create(
                Principal(
                    id=args.username,
                    role=args.role,
                    purpose=args.purpose,
                    sources=tuple(args.source),
                    customer_id=args.customer,
                    permissions=tuple(args.permission),
                ),
                password,
            )
    except (Error, ValueError, OSError) as error:
        parser.exit(1, f"{error.code if isinstance(error, Error) else 'provisioning_failed'}\n")


if __name__ == "__main__":
    main()
