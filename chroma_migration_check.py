#!/usr/bin/env python3
"""Offline migration gate for explicitly exported Chroma dense records."""

import argparse
import hashlib
import json
import math
import os
import struct
import sys
import tempfile
from collections import Counter
from pathlib import Path

FORMAT = "dense-record-snapshot/v1"
FIELDS = ("document", "metadata", "embedding")
MAX_LINE = 1024 * 1024
MAX_INPUT = 256 * 1024 * 1024
MAX_ROWS = 100_000
MAX_DIMS = 65_536
MAX_PAGE = 8 * 1024 * 1024


class Invalid(ValueError):
    """An input cannot support a complete comparison."""


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise Invalid("duplicate JSON key")
        result[key] = value
    return result


def invalid_constant(_):
    raise Invalid("invalid JSON constant")


def load(raw):
    return json.loads(
        raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid_constant
    )


def canonical(value):
    return json.dumps(
        value, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False
    ).encode("ascii")


def digest(raw):
    return hashlib.sha256(raw).digest()


def fingerprints(row):
    if not isinstance(row, dict) or set(row) != {"id", *FIELDS}:
        raise Invalid("record must contain exactly id, document, metadata, embedding")
    identifier, doc, meta, vector = (row[k] for k in ("id", *FIELDS))
    if not isinstance(identifier, str) or not identifier or len(identifier) > 4096:
        raise Invalid("id must be a nonempty string of at most 4096 characters")
    identifier = identifier.encode("utf-8")
    if doc is not None and not isinstance(doc, str):
        raise Invalid("document must be a string or null")
    if doc is not None:
        doc.encode("utf-8")  # reject unpaired surrogate code points
    if meta is not None and not isinstance(meta, dict):
        raise Invalid("metadata must be an object or null")
    if not isinstance(vector, list) or not 1 <= len(vector) <= MAX_DIMS:
        raise Invalid("embedding must be a nonempty bounded numeric array")
    packed = bytearray()
    for value in vector:
        if type(value) not in (int, float) or not math.isfinite(value):
            raise Invalid("embedding entries must be finite numbers")
        # Treat signed zero as the same numeric value.
        packed.extend(struct.pack(">d", value if value else 0.0))
    return digest(identifier), (digest(canonical(doc)), digest(canonical(meta)), digest(packed)), len(vector)


def bounded_lines(file):
    size = 0
    while raw := file.readline(MAX_LINE + 1):
        size += len(raw)
        if len(raw) > MAX_LINE or size > MAX_INPUT:
            raise Invalid("snapshot exceeds line or total byte limit")
        yield raw


def collect(path, expected):
    entries = {}
    dim = None
    with path.open("rb") as file:
        lines = bounded_lines(file)
        if load(next(lines, b"null")) != {"format": FORMAT}:
            raise Invalid("missing or invalid snapshot header")
        for index, raw in enumerate(lines, 2):
            try:
                identifier, checksums, n = fingerprints(load(raw))
            except (ValueError, OverflowError, RecursionError, UnicodeError):
                raise Invalid(f"invalid record at line {index}") from None
            if identifier in entries:
                raise Invalid(f"duplicate ID at line {index}")
            if dim is not None and n != dim:
                raise Invalid(f"mixed embedding dimensions at line {index}")
            dim = n
            entries[identifier] = checksums
            if len(entries) > expected:
                raise Invalid("observed count exceeds independently supplied count")
    if len(entries) != expected:
        raise Invalid("observed count differs from independently supplied count")
    return entries, dim


def compare(source, target, source_count, target_count):
    inventories = []
    for side, path, expected in (("source", source, source_count), ("target", target, target_count)):
        try:
            inventories.append(collect(path, expected))
        except Invalid as exc:
            raise Invalid(f"{side}: {exc}") from None
        except (OSError, ValueError, OverflowError, RecursionError, UnicodeError):
            raise Invalid(f"{side}: cannot read or decode snapshot") from None
    (left, left_dim), (right, right_dim) = inventories
    changed = Counter({k: 0 for k in FIELDS})
    mismatch = shared = 0
    for key, checksums in left.items():
        if key not in right:
            continue
        shared += 1
        other = right[key]
        if checksums != other:
            mismatch += 1
            for field, old, new in zip(FIELDS, checksums, other):
                changed[field] += old != new
    missing, extra = len(left) - shared, len(right) - shared
    return {
        "format": "dense-record-comparison/v1",
        "status": "different" if missing or extra or mismatch else "match",
        "source_count": len(left),
        "target_count": len(right),
        "source_embedding_dimensions": left_dim,
        "target_embedding_dimensions": right_dim,
        "shared": shared,
        "missing_from_target": missing,
        "extra_in_target": extra,
        "changed_shared_records": mismatch,
        "changed_fields": dict(changed),
    }


def snapshot(pages, expected):
    """Yield a bounded conversion of saved Get pages."""
    seen = set()
    dimensions = None
    size = 0
    raw_total = 0
    yield canonical({"format": FORMAT}) + b"\n"
    for index, path in enumerate(pages, 1):
        try:
            with path.open("rb") as file:
                raw = file.read(MAX_PAGE + 1)
            raw_total += len(raw)
            if len(raw) > MAX_PAGE or raw_total > MAX_INPUT:
                raise Invalid("captured pages exceed input limits")
            page = load(raw)
            if not isinstance(page, dict):
                raise Invalid("expected a JSON object")
            names = ("ids", "documents", "metadatas", "embeddings")
            columns = [page.get(k) for k in names]
            if any(not isinstance(value, list) for value in columns):
                raise Invalid("expected explicit arrays for all four fields")
            if len({len(column) for column in columns}) != 1:
                raise Invalid("unaligned Get arrays")
            for identifier, document, metadata, embedding in zip(*columns):
                row = dict(id=identifier, document=document, metadata=metadata, embedding=embedding)
                key, _, dim = fingerprints(row)
                if key in seen:
                    raise Invalid("duplicate ID")
                if dimensions is not None and dimensions != dim:
                    raise Invalid("mixed embedding dimensions")
                dimensions = dim
                seen.add(key)
                encoded = canonical(row) + b"\n"
                size += len(encoded)
                if len(encoded) > MAX_LINE or size > MAX_INPUT - 128:
                    raise Invalid("snapshot exceeds line or total byte limit")
                if len(seen) > expected:
                    raise Invalid("observed count exceeds independently supplied count")
                yield encoded
        except Invalid as exc:
            raise Invalid(f"page {index}: {exc}") from None
        except (OSError, ValueError, OverflowError, RecursionError, UnicodeError):
            raise Invalid(f"page {index}: cannot read, decode or validate Get page") from None
    if len(seen) != expected:
        raise Invalid("observed count differs from independently supplied count")


def count(value):
    try:
        result = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("count must be an integer") from exc
    if not 0 <= result <= MAX_ROWS:
        raise argparse.ArgumentTypeError(f"count must be between 0 and {MAX_ROWS}")
    return result


def write_snapshot(pages, expected, output):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix=".chroma-snapshot-", dir=output.parent, delete=False
        ) as file:
            temporary = Path(file.name)
            for raw in snapshot(pages, expected):
                file.write(raw)
            file.flush()
            os.fsync(file.fileno())
        # Atomic publication without replacing an existing file or symlink.
        os.link(temporary, output)
    except OSError:
        raise Invalid("cannot create snapshot; output must be unused and on a filesystem supporting hard links") from None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("compare", help="compare validated snapshots")
    check.add_argument("source", type=Path)
    check.add_argument("target", type=Path)
    check.add_argument("--source-count", required=True, type=count)
    check.add_argument("--target-count", required=True, type=count)
    convert = sub.add_parser("snapshot", help="convert authorized saved JSON Get pages")
    convert.add_argument("pages", nargs="+", type=Path)
    convert.add_argument("--count", required=True, type=count)
    convert.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "compare":
            report = compare(args.source, args.target, args.source_count, args.target_count)
            print(json.dumps(report, indent=2, sort_keys=True))
            return 0 if report["status"] == "match" else 1
        write_snapshot(args.pages, args.count, args.output)
        return 0
    except BrokenPipeError:
        return 2
    except Invalid as exc:
        print(f"Invalid input: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
