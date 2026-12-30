"""Turn projected gateway events, provider CSV and ledger CSV into one trace."""

import argparse
import csv
import io
import json
from pathlib import Path
import re

from model import SCHEMA, validate
from verify import _object, _read, _invalid_number, fields, MAX_INPUT, require

STATEMENT = ("attempt", "prompt_tokens", "cached_tokens", "completion_tokens", "total_tokens", "amount")
LEDGER = ("request", "tenant", "attempt", "amount")


def canonical(data):
    return (json.dumps(data, indent=2, allow_nan=False) + "\n").encode("utf-8")


def load(value):
    return json.loads(value, object_pairs_hook=_object, parse_constant=_invalid_number,
                      parse_float=_invalid_number)


def rows(path, names):
    reader = csv.reader(io.StringIO(_read(path, MAX_INPUT).decode("utf-8"), newline=""), strict=True)
    require(tuple(next(reader, ())) == names, f"unexpected {path.name} header")
    for row in reader:
        require(len(row) == len(names) and all(re.fullmatch(r"0|[1-9][0-9]{0,18}", x) for x in row),
                f"invalid {path.name} line {reader.line_num}")
        yield dict(zip(names, map(int, row)))


def read_window(source):
    rates = fields(load(_read(source / "rates.json", MAX_INPUT).decode("utf-8")), "provider", "retail")
    attempts = [load(line) for line in _read(source / "attempts.jsonl", MAX_INPUT).decode("utf-8").splitlines()]
    statement = []
    for row in rows(source / "statement.csv", STATEMENT):
        attempt, amount = row.pop("attempt"), row.pop("amount")
        row["prompt_tokens_details"] = dict(cached_tokens=row.pop("cached_tokens"))
        statement.append(dict(attempt=attempt, usage=row, amount=amount))
    return validate(dict(schema=SCHEMA, provider=rates["provider"], retail=rates["retail"],
                         attempts=attempts, statement=statement, ledger=list(rows(source / "ledger.csv", LEDGER))))


def append(previous, following):
    require(all(previous[k] == following[k] for k in ("provider", "retail")),
            "windows use different rates")
    return validate({**previous, **{k: previous[k] + following[k]
                                   for k in ("attempts", "ledger", "statement")}})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="folder with rates.json, attempts.jsonl, statement.csv and ledger.csv")
    parser.add_argument("output", type=Path, help="new trace file")
    parser.add_argument("--then", type=Path, metavar="NEXT", action="append", default=[],
                        help="append another chronological source folder at the same rates")
    args = parser.parse_args()
    try:
        data = read_window(args.source)
        for folder in args.then:
            data = append(data, read_window(folder))
        result = canonical(data)
        require(len(result) <= MAX_INPUT, "trace too large")
        with args.output.open("xb") as dest:
            dest.write(result)
    except (OSError, csv.Error, ValueError, TypeError, RecursionError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
