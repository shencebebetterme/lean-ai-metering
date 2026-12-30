"""Measure a local SSE stream through the OpenAI SDK, LiteLLM prices and two SQLite files."""

from __future__ import annotations

import argparse
from collections import deque
from contextlib import chdir, closing, contextmanager
import csv
from dataclasses import dataclass
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, HTTPServer
from importlib import metadata
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Thread

from export import canonical, read_window, LEDGER, STATEMENT
from verify import require


HOST = "127.0.0.1"
MODEL = "local-meter"
NANO = 10**9
RATES = dict(provider=dict(input=2000, cached=500, output=8000),
             retail=dict(input=3000, cached=750, output=12000))


@dataclass(frozen=True)
class Call:
    id: int
    request: int
    tenant: int
    prompt: str
    answer: str
    cut: str = ""  # "before_stop" or "before_usage"
    retry: Call | None = None


# Synthetic text. The serving fixture counts the message content and answer with
# tiktoken, without chat framing or server-side tools. No model is run.
BASELINE = (Call(1, 100, 7, " note" * 256, " ok" * 16),)
RETRY = (Call(11, 101, 7, " report" * 1408, " item" * 48, "before_usage",
              Call(13, 101, 7, " report" * 1408, " item" * 48)),
         Call(12, 102, 9, " summary" * 1152, " item" * 24))
# In a second window, the same business request is submitted with a fresh attempt ID.
REOPEN = (Call(14, 101, 7, " report" * 1408, " item" * 48),)
ALTERNATE = (Call(21, 201, 7, " detail" * 1536, " item" * 4, "before_stop"),
             Call(22, 202, 7, " total" * 2048, " ok" * 16))


class Meter:
    """Local policy. Reuse complete 256-token prompt pages within each tenant."""

    def __init__(self, encoding):
        self.encode = encoding.encode_ordinary
        self.prefixes = set()
        # Two unrelated conversations have warm prefixes before this billing window.
        self.count(9, " summary" * 1024, "")
        self.count(7, " detail" * 1024, "")

    def count(self, tenant, prompt, answer):
        ids = tuple(self.encode(prompt))
        pages = [(tenant, ids[:end]) for end in range(256, len(ids) + 1, 256)]
        cached = max((len(prefix) for owner, prefix in pages if (owner, prefix) in self.prefixes), default=0)
        self.prefixes.update(pages)
        output = len(self.encode(answer))
        return dict(prompt_tokens=len(ids), completion_tokens=output, total_tokens=len(ids) + output,
                    prompt_tokens_details=dict(cached_tokens=cached))


def local_only(event, args):
    if event == "socket.connect" and args[1][0] != HOST:
        raise RuntimeError("only loopback connections permitted")
    if event == "socket.getaddrinfo" and args[0] not in (HOST, b"127.0.0.1"):
        raise RuntimeError("non-local resolution disabled")


def dependencies():
    # Process-local isolation. Only a literal dummy API key goes to loopback.
    for name in list(os.environ):
        if name.startswith(("LITELLM_", "OPENAI_", "AZURE_", "AWS_", "HF_")) or name.lower().endswith("_proxy"):
            del os.environ[name]
    os.environ.update(LITELLM_MODE="PRODUCTION", LITELLM_LOCAL_MODEL_COST_MAP="True",
                      LITELLM_OFFLINE_MODE="true", HF_HUB_OFFLINE="1")
    sys.addaudithook(local_only)
    for name, version in (("openai", "3.76.1"), ("litellm", "1.116.0"), ("tiktoken", "0.14.0")):
        require(metadata.version(name) == version, f"requires {name}=={version}")
    cache = Path.cwd() / "bpe-cache"
    bundled = metadata.distribution("litellm").locate_file("litellm/litellm_core_utils/tokenizers")
    cache.mkdir()
    for path in bundled.iterdir():
        if path.is_file() and len(path.name) == 40:
            shutil.copyfile(path, cache / path.name)
    os.environ["TIKTOKEN_CACHE_DIR"] = str(cache)
    import tiktoken
    encoding = tiktoken.get_encoding("cl100k_base")
    import litellm
    import openai
    import httpx2
    from litellm.types.utils import Usage
    litellm.suppress_debug_info = True
    r = RATES["provider"]
    litellm.register_model({
        MODEL: dict(litellm_provider="openai", mode="chat", max_tokens=128000,
                    input_cost_per_token=r["input"] / NANO,
                    cache_read_input_token_cost=r["cached"] / NANO,
                    output_cost_per_token=r["output"] / NANO)
    })

    def invoice(usage):
        parts = litellm.cost_per_token(model=MODEL, custom_llm_provider="openai", usage_object=Usage(**usage),
                                       prompt_tokens=usage["prompt_tokens"],
                                       completion_tokens=usage["completion_tokens"])
        amount = sum(Decimal(str(x)) for x in parts) * NANO
        units = round(amount)
        require(abs(amount - units) < Decimal("0.000001"), "non-integral provider price")
        return units

    return openai, httpx2, invoice, encoding


def frame(obj):
    return b"data: " + json.dumps(obj, separators=(",", ":")).encode() + b"\n\n"


def stream(call, usage):
    common = dict(id=f"chatcmpl-{call.id}", object="chat.completion.chunk", model=MODEL, created=1700000000)
    first = frame(dict(**common, choices=[dict(index=0, delta=dict(role="assistant", content=call.answer),
                                                  finish_reason=None)], usage=None))
    stop = frame(dict(**common, choices=[dict(index=0, delta={}, finish_reason="stop")], usage=None))
    tail = frame(dict(**common, choices=[], usage=usage)) + b"data: [DONE]\n\n"
    full = first + stop + tail
    sent = {"before_stop": first, "before_usage": first + stop, "": full}
    return len(full), sent[call.cut]


@contextmanager
def endpoint(db, invoice, calls, meter):
    failures = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_):
            pass

        def do_POST(self):
            try:
                self.connection.settimeout(10)
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                require(self.path == "/v1/chat/completions", "unexpected SDK endpoint")
                require(request["model"] == MODEL and request["stream"] is True and
                        request["stream_options"]["include_usage"] is True, "usage was not requested")
                call = calls[int(self.headers["X-Meter-Attempt"])]
                usage = meter.count(call.tenant, request["messages"][0]["content"], call.answer)
                # The provider commits before sending the stream. Its usage survives a missing SSE tail.
                with closing(sqlite3.connect(db)) as conn, conn:
                    conn.execute("INSERT INTO statement VALUES (?, ?, ?, ?, ?, ?)",
                                 (call.id, usage["prompt_tokens"], usage["prompt_tokens_details"]["cached_tokens"],
                                  usage["completion_tokens"], usage["total_tokens"], invoice(usage)))
                size, body = stream(call, usage)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(size))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()
                self.close_connection = True
            except Exception as exc:
                failures.append(exc)
                self.close_connection = True

    with HTTPServer((HOST, 0), Handler) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        worker.start()
        try:
            yield f"http://{HOST}:{server.server_port}/v1"
        finally:
            server.shutdown()
            worker.join()
            if failures:
                raise failures[0]


def observe(client, openai, httpx2, call):
    pieces, stop, interrupted, usage = [], False, False, None
    try:
        with client.chat.completions.create(
            model=MODEL, messages=[dict(role="user", content=call.prompt)],
            stream=True, stream_options={"include_usage": True},
            extra_headers={"X-Meter-Attempt": str(call.id)},
        ) as events:
            for chunk in events:
                require(chunk.id == f"chatcmpl-{call.id}" and usage is None, "unexpected chunk order or ID")
                for choice in chunk.choices:
                    if choice.delta.content:
                        pieces.append(choice.delta.content)
                    if choice.finish_reason == "stop":
                        stop = True
                if chunk.usage is not None:
                    require(stop and not chunk.choices, "usage without a preceding stop")
                    usage = chunk.usage.model_dump(exclude_none=True)
    except openai.APIConnectionError as error:
        if not isinstance(error.__cause__, httpx2.RemoteProtocolError):
            raise
        interrupted = True
    require(pieces == [call.answer] and interrupted == bool(call.cut), "unexpected SDK transport outcome")
    require(stop == (call.cut != "before_stop") and (usage is None) == interrupted,
            "SDK stream contents diverged")
    return dict(id=call.id, request=call.request, tenant=call.tenant, stop=stop,
                delivered=not interrupted, usage=usage)


def post(db, wrong):
    # The negative control is a real SQL join by ordinal across different sort orders.
    # Both request and physical attempt remain unique even when their pairing is wrong.
    join = "o.pos = d.pos" if wrong else "o.request = d.request"
    query = f"""
        WITH owners AS (
          SELECT request, tenant, row_number() OVER (ORDER BY request) AS pos FROM orders
        ), debits AS (
          SELECT request, id, row_number() OVER (ORDER BY id) AS pos,
                 (prompt - cached) * ? + cached * ? + completion * ? AS cost
          FROM gateway WHERE delivered = 1
        )
        INSERT INTO ledger
        SELECT o.request, o.tenant, d.id, d.cost FROM owners o JOIN debits d ON {join}
    """
    r = RATES["retail"]
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(query, (r["input"], r["cached"], r["output"]))


def csv_file(path, names, rows):
    with path.open("x", encoding="utf-8", newline="") as f:
        out = csv.writer(f, lineterminator="\n")
        out.writerow(names)
        out.writerows(rows)


def window(where, source, calls, deps, *, wrong=False, lag=False):
    openai, httpx2, invoice, encoding = deps
    where.mkdir()
    source.mkdir()
    provider, gateway = where / "provider.sqlite", where / "gateway.sqlite"
    with closing(sqlite3.connect(provider)) as conn, conn:
        conn.execute("""CREATE TABLE statement(
                     attempt INTEGER PRIMARY KEY, prompt INTEGER, cached INTEGER,
                     completion INTEGER, total INTEGER, amount INTEGER)""")
    with closing(sqlite3.connect(gateway)) as conn, conn:
        conn.executescript("""
            CREATE TABLE orders(request INTEGER PRIMARY KEY, tenant INTEGER);
            CREATE TABLE gateway(id INTEGER PRIMARY KEY, request INTEGER, delivered INTEGER,
                                 prompt INTEGER, cached INTEGER, completion INTEGER);
            CREATE TABLE ledger(request INTEGER PRIMARY KEY, tenant INTEGER, attempt INTEGER UNIQUE, amount INTEGER);
        """)
        conn.executemany("INSERT INTO orders VALUES (?, ?)", [(c.request, c.tenant) for c in calls])
    by_id = {}
    queue = deque(calls)
    with endpoint(provider, invoice, by_id, Meter(encoding)) as url, openai.OpenAI(
        base_url=url, api_key="offline-test", max_retries=0,
        http_client=openai.DefaultHttpxClient(trust_env=False, follow_redirects=False, timeout=30.0),
    ) as client, (source / "attempts.jsonl").open("x", encoding="utf-8") as events:
        while queue:
            call = queue.popleft()
            by_id[call.id] = call
            record = observe(client, openai, httpx2, call)
            events.write(json.dumps(record, separators=(",", ":")) + "\n")
            u = record["usage"]
            with closing(sqlite3.connect(gateway)) as conn, conn:
                conn.execute("INSERT INTO gateway VALUES (?, ?, ?, ?, ?, ?)",
                             (call.id, call.request, record["delivered"],
                              u and u["prompt_tokens"], u and u["prompt_tokens_details"]["cached_tokens"],
                              u and u["completion_tokens"]))
            if not record["delivered"] and call.retry:
                queue.append(call.retry)
    post(gateway, wrong)
    # Read both databases after reopening. The lag case withholds an invoice line at export.
    with closing(sqlite3.connect(provider)) as conn:
        rows = list(conn.execute("SELECT * FROM statement ORDER BY attempt DESC"))
        require(len(rows) == len(by_id), "lost provider row")
        csv_file(source / "statement.csv", STATEMENT, rows[:-1] if lag else rows)
    with closing(sqlite3.connect(gateway)) as conn:
        csv_file(source / "ledger.csv", LEDGER, conn.execute("SELECT * FROM ledger ORDER BY request"))
    (source / "rates.json").write_bytes(canonical(RATES))
    return read_window(source)


def recapture(out, sources):
    out = out.resolve()
    sources = sources.resolve() if sources else None
    require(not out.exists(), "use a new output directory")
    if sources:
        require(not sources.exists() and sources != out, "use a separate new sources directory")
    with TemporaryDirectory() as tmp, chdir(tmp):
        scratch = Path(tmp)
        # Do not let packages load ambient .env files from the caller's directory.
        deps = dependencies()
        source_root = sources or scratch / "sources"
        source_root.mkdir()
        names = dict(baseline=BASELINE, good=RETRY, alternate=ALTERNATE, bad=RETRY, pending=RETRY)
        snapshots = {name: window(scratch / name, source_root / name, plan, deps,
                                  wrong=name == "bad", lag=name == "pending")
                     for name, plan in names.items()}
        if sources:
            window(scratch / "reopened", source_root / "reopened", REOPEN, deps)
        out.mkdir()
        for name, data in snapshots.items():
            (out / f"{name}.json").write_bytes(canonical(data))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path, help="new output directory")
    parser.add_argument("--sources", type=Path, help="also save projected gateway, invoice and ledger data")
    args = parser.parse_args()
    try:
        recapture(args.out, args.sources)
    except (OSError, sqlite3.Error, ImportError, ValueError, RuntimeError, KeyError,
            metadata.PackageNotFoundError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
