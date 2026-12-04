import hashlib
import hmac
from collections import defaultdict

import networkx as nx

from veilix.db.models import Schema, Table
from veilix.db.source import Scalar
from veilix.discovery import Catalogue, Evidence, Relationship, clean
from veilix.domain import Kind, Tag, canonical

type Samples = dict[str, dict[str, list[Scalar]]]
type ColumnNode = tuple[str, str, str, str]

MIN_SUPPORT = 5
MAX_HOPS = 3
COPY_HINTS = {"payer_name", "payee_name", "requester", "holder_name", "recipient_name"}
COMMON = {"unknown", "none", "null", "test", "n/a", "anonymous", "redacted", "not available"}
COPY_KINDS = {Kind.NAME, Kind.EMAIL, Kind.PHONE, Kind.ADDRESS, Kind.ACCOUNT, Kind.UPI}


def token(key: bytes, value: Scalar) -> str | None:
    if value is None:
        return None
    normalized = " ".join(clean(str(value)).casefold().split())
    if not normalized or normalized in COMMON:
        return None
    return hmac.new(
        key, canonical(["veilix:overlap", normalized]).encode(), hashlib.sha256
    ).hexdigest()


def mapped_rows(
    tables: dict[str, Table],
    samples: Samples,
    src: str,
    dst: str,
) -> list[tuple[int, int]]:
    """Follow up to two reflected FK steps, requiring unique sampled target keys."""
    paths = []

    def walk(name: str, pairs: list[tuple[int, int]], visited: tuple[str, ...]) -> None:
        if name == dst and visited:
            paths.append(pairs)
            return
        if len(visited) >= 2:
            return
        for fk in tables[name].foreign_keys:
            if fk.table in (*visited, name):
                continue
            target = samples[fk.table]
            local = samples[name]
            if not all(column in local for column in fk.columns):
                continue
            if not all(column in target for column in fk.target_columns):
                continue
            lookup: dict[tuple, list[int]] = defaultdict(list)
            for idx, row in enumerate(
                zip(*(target[col] for col in fk.target_columns), strict=True)
            ):
                if None not in row:
                    lookup[row].append(idx)
            mapped = []
            for origin, offset in pairs:
                ref = tuple(local[col][offset] for col in fk.columns)
                matches = lookup.get(ref, [])
                if len(matches) == 1:
                    mapped.append((origin, matches[0]))
            walk(fk.table, mapped, (*visited, name))

    length = len(next(iter(samples[src].values()), []))
    walk(src, [(i, i) for i in range(length)], ())
    # Multiple paths describe different meanings. Use only an unambiguous route.
    return paths[0] if len(paths) == 1 else []


def enrich(schema: Schema, catalogue: Catalogue, samples: Samples, key: bytes) -> Catalogue:
    graph = nx.MultiDiGraph()
    tables = {table.name: table for table in schema.tables}
    stamp = (schema.source, schema.namespace)
    entries = {(*stamp, entry.table, entry.column): entry for entry in catalogue.columns}
    graph.add_nodes_from(entries)
    edges: list[Relationship] = []
    fingerprints: dict[ColumnNode, list[str | None]] = {}
    for table in schema.tables:
        for fk in table.foreign_keys:
            for src, dst in zip(fk.columns, fk.target_columns, strict=True):
                left, right = (*stamp, table.name, src), (*stamp, fk.table, dst)
                graph.add_edge(left, right, kind="foreign_key")
                edges.append(Relationship(origin=left, target=right, kind="foreign_key"))
        for column in table.columns:
            if column.family == "text":
                node = (*stamp, table.name, column.name)
                values = samples[table.name].get(column.name, [])
                fingerprints[node] = [token(key, value) for value in values]

    # Bound work on broad or sparsely sampled schemas.
    distinct = {node: set(filter(None, values)) for node, values in fingerprints.items()}
    eligible = sorted(node for node, values in distinct.items() if len(values) >= MIN_SUPPORT)
    eligibility = [node for node in eligible if entries[node].kind in COPY_KINDS | {Kind.OTHER}]
    if len(eligibility) > 256:
        return catalogue.model_copy(update={"relationships": tuple(edges)})
    paths = {}
    for dst in eligibility:
        if entries[dst].tags != (Tag.UNKNOWN,):
            continue
        for src in eligibility:
            if src[2] == dst[2]:
                continue
            overlap = len(distinct[src] & distinct[dst])
            if overlap < MIN_SUPPORT or overlap / len(distinct[dst]) < 0.9:
                continue
            pair = (dst[2], src[2])
            if pair not in paths:
                paths[pair] = mapped_rows(tables, samples, *pair)
            comparable = [
                (fingerprints[dst][left], fingerprints[src][right])
                for left, right in paths[pair]
                if fingerprints[dst][left] is not None and fingerprints[src][right] is not None
            ]
            matches = sum(left == right for left, right in comparable)
            containment = overlap / len(distinct[dst])
            correspondence = matches / len(comparable) if comparable else 0.0
            if len(comparable) >= MIN_SUPPORT and correspondence >= 0.95:
                kind = "correspondence"
            elif (
                not comparable
                and dst[3].lower() in COPY_HINTS
                and entries[src].kind == Kind.NAME
                and containment == 1.0
                and overlap >= 10
                and overlap / len(distinct[src]) >= 0.9
            ):
                kind = "compatible_overlap"
            else:
                continue
            edge = Relationship(
                origin=src,
                target=dst,
                kind=kind,
                support=overlap,
                containment=containment,
                matched_rows=matches,
                comparable_rows=len(comparable),
            )
            graph.add_edge(src, dst, kind=kind, evidence=edge)

    propagated = dict(entries)
    frontier = sorted(
        node
        for node, entry in entries.items()
        if Tag.PII in entry.tags and entry.kind in COPY_KINDS
    )
    for _ in range(MAX_HOPS):
        candidates = defaultdict(list)
        for src in frontier:
            for _, dst, attributes in graph.out_edges(src, data=True):
                edge = attributes.get("evidence")
                if edge is not None and propagated[dst].tags == (Tag.UNKNOWN,):
                    candidates[dst].append((src, edge))
        frontier = []
        for dst, evidence in sorted(candidates.items()):
            kinds = {propagated[src].kind for src, _ in evidence}
            # Conflicting sources leave the column restricted and unclassified.
            if len(kinds) != 1:
                continue
            src, edge = max(
                evidence, key=lambda pair: (pair[1].matched_rows, pair[1].support, pair[0])
            )
            parent = propagated[src]
            target = entries[dst]
            proof = Evidence(
                rule=f"relationship:{edge.kind}",
                count=edge.support,
                total=len(distinct[dst]),
            )
            propagated[dst] = target.model_copy(
                update={
                    "tags": (Tag.PII,),
                    "kind": parent.kind,
                    "review": False,
                    "confidence": round(min(parent.confidence, edge.containment) * 0.96, 3),
                    "evidence": (*target.evidence, proof),
                    "provenance": (*parent.provenance, ".".join(src)),
                }
            )
            edges.append(edge)
            frontier.append(dst)
        if not frontier:
            break
    return catalogue.model_copy(
        update={
            "columns": tuple(propagated.values()),
            "relationships": tuple(edges),
            "detector_version": "relationships-1",
        }
    )
