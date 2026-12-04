import hashlib

from veilix.domain import Model, canonical


class Column(Model):
    name: str
    declared_type: str
    family: str
    nullable: bool


class ForeignKey(Model):
    columns: tuple[str, ...]
    table: str
    target_columns: tuple[str, ...]


class Table(Model):
    name: str
    columns: tuple[Column, ...]
    primary_key: tuple[str, ...]
    foreign_keys: tuple[ForeignKey, ...]
    unique: tuple[tuple[str, ...], ...]
    checks: int


class Schema(Model):
    source: str
    namespace: str
    tables: tuple[Table, ...]
    ddl_epoch: str = ""

    @property
    def version(self) -> str:
        digest = canonical(self.model_dump(mode="json")).encode()
        return hashlib.sha256(digest).hexdigest()

    def table(self, name: str) -> Table | None:
        return next((table for table in self.tables if table.name == name), None)
