import json
import os
import secrets
from pathlib import Path

from veilix.admin import demo_identities
from veilix.auth import Auth
from veilix.config import Settings
from veilix.control import Control
from veilix.dataset.fixture import fixture, provision
from veilix.domain import Error


def initialize(directory: Path, env_file: Path) -> None:
    if env_file.exists():
        raise Error("configuration_already_exists")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    database = directory / "bank.sqlite"
    environment_sources = [
        {
            "id": "sqlite",
            "dialect": "sqlite",
            "namespace": "main",
            "location": str(database.resolve()),
        },
    ]
    postgres_reader = os.getenv("VEILIX_DEMO_PG_READER")
    if postgres_reader:
        environment_sources.append(
            {
                "id": "postgres",
                "dialect": "postgres",
                "namespace": os.getenv("VEILIX_DEMO_PG_SCHEMA", "public"),
                "location": postgres_reader,
            }
        )
    provision(database, fixture())
    keys = [secrets.token_urlsafe(48) for _ in range(4)]
    control_path = directory / "control.sqlite"
    values = {
        "VEILIX_CONTROL_PATH": str(control_path.resolve()),
        "VEILIX_SOURCES": json.dumps(environment_sources, separators=(",", ":")),
        "VEILIX_DEMO": "true",
        "VEILIX_JWT_KEY": keys[0],
        "VEILIX_OVERLAP_KEY": keys[1],
        "VEILIX_MASKING_KEYS": json.dumps({"1": keys[2]}, separators=(",", ":")),
        "VEILIX_AUDIT_KEYS": json.dumps({"1": keys[3]}, separators=(",", ":")),
    }
    with os.fdopen(os.open(env_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as file:
        for name, value in values.items():
            file.write(f"{name}={value}\n")
    settings = Settings(_env_file=env_file)
    control = Control(settings.control_path)
    control.initialize()
    demo_identities(
        Auth(control, keys[0].encode()),
        tuple(c.id for c in settings.sources),
        directory / "credentials.json",
    )


def main() -> None:
    try:
        initialize(Path("data/demo"), Path(".env"))
    except (ValueError, OSError, Error) as error:
        raise SystemExit(error.code if isinstance(error, Error) else "demo_setup_failed") from None
    print("Synthetic demo initialized. Generated passwords are in data/demo/credentials.json.")


if __name__ == "__main__":
    main()
