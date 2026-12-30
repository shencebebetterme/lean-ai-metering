"""All tests run without SDKs, databases or network access."""

from copy import deepcopy
from hashlib import sha256
import itertools
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from export import append, canonical, read_window
from model import MAX_COUNT, MAX_RATE, MAX_ROWS, diagnose, issue, literal, validate
from verify import replay

EXAMPLES = ROOT / "examples"
CASES = dict(baseline=(0, "closed", 640000, 960000),
             good=(0, "closed", 5440000, 3360000),
             alternate=(0, "closed", 5792000, 6336000),
             bad=(1, "mismatch", 5440000, 3360000),
             pending=(1, "pending", 2240000, 3360000))


def fixture(name="good"):
    return json.loads((EXAMPLES / f"{name}.json").read_bytes())


def run(script, *args, cwd=None):
    return subprocess.run([sys.executable, "-S", ROOT / "scripts" / script, *args],
                          cwd=cwd, capture_output=True, timeout=220)


def kernel(source):
    proc = subprocess.run(["lake", "env", "lean", "--trust=0", "-s64000",
                           "-DwarningAsError=true", "--stdin"], input=source,
                          text=True, cwd=ROOT, capture_output=True, timeout=240)
    if proc.returncode != 0:
        raise AssertionError((proc.stdout + proc.stderr)[-3000:])


def batch(cases):
    # Each closed or rejected record gets its own proof, compiled together.
    parts = ["import AIMetering"]
    for i, (data, expected) in enumerate(cases):
        r, src = issue(data)
        if r["status"] != expected:
            raise AssertionError((i, data, expected, r))
        body = src.removeprefix("import AIMetering").replace("Replay", f"Scenario{i}")
        parts.append(body)
    kernel("\n".join(parts))


def max_window():
    data = fixture("baseline")
    for idx in range(1, MAX_ROWS):
        a, e, c = [deepcopy(data[k][0]) for k in ("attempts", "statement", "ledger")]
        a.update(id=idx + 1, request=idx + 100, tenant=idx + 100)
        e["attempt"] = a["id"]
        c.update(tenant=a["tenant"], request=a["request"], attempt=a["id"])
        data["attempts"].append(a)
        data["ledger"].append(c)
        data["statement"].append(e)
    data["statement"].reverse()
    data["ledger"].reverse()
    return data


class Meter(unittest.TestCase):
    def test_verify_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for name, (exit_code, expected, spend, retail) in CASES.items():
                raw = (EXAMPLES / f"{name}.json").read_bytes()
                trace, cert = work / f"{name}.json", work / f"{name}.lean"
                trace.write_bytes(raw)
                issued = run("verify.py", trace, "--write", cert, cwd=tmp)
                self.assertEqual(issued.returncode, exit_code, issued.stderr)
                observed = json.loads(issued.stdout)
                self.assertIs(observed["verified"], True)
                self.assertIs(observed["accepted"], exit_code == 0)
                self.assertEqual(observed["status"], expected)
                self.assertEqual(observed["providerObservedNanoUSD"], spend)
                self.assertEqual(observed["retailPostedNanoUSD"], retail)
                prefix = "-- input-sha256 " + sha256(raw).hexdigest() + "\n"
                self.assertTrue(cert.read_text().startswith(prefix))
                saved = cert.read_bytes()
                verified = run("verify.py", trace, "--verify", cert, cwd=tmp)
                self.assertEqual((verified.returncode, verified.stdout), (exit_code, issued.stdout), verified.stderr)
                self.assertEqual(saved, cert.read_bytes())
                self.assertEqual(run("verify.py", trace, "--write", cert).returncode, 2)
                self.assertEqual(saved, cert.read_bytes())
            for name, other in itertools.permutations(CASES, 2):
                result = run("verify.py", work / f"{name}.json", "--verify", work / f"{other}.lean")
                self.assertEqual(result.returncode, 2)
                self.assertIn(b"certificate mismatch", result.stderr)
                self.assertEqual(result.stdout, b"")

    def test_equal_aggregates_and_pending(self):
        good, bad, waiting = map(fixture, ("good", "bad", "pending"))
        rg, rb, rw = map(diagnose, (good, bad, waiting))
        self.assertEqual((good["attempts"], good["statement"]), (bad["attempts"], bad["statement"]))
        self.assertEqual(good["ledger"], waiting["ledger"])
        self.assertEqual(rg["undelivered"], [11])
        self.assertEqual(rg["withoutUsage"], [11])
        self.assertEqual(rw["pending"], [11])
        self.assertEqual(rb["shifted"], [dict(tenant=7, due=1920000, posted=1440000),
                                         dict(tenant=9, due=1440000, posted=1920000)])
        self.assertEqual(rb["unexpected"], bad["ledger"])
        self.assertCountEqual(rb["missing"], good["ledger"])
        self.assertEqual(rg["retailDueNanoUSD"], rb["retailPostedNanoUSD"])
        rows = [literal(fixture(k)).replace("def sample", "def " + ("waiting" if k == "pending" else k))
                for k in ("baseline", "good", "bad", "pending")]
        rows.append(literal(read_window(EXAMPLES / "source/reopened")).replace("def sample", "def reopened"))
        rows.append(literal(fixture("alternate")).replace("def sample", "def alternative"))
        template = (ROOT / "tests/Window.lean.in").read_text()
        kernel(template.replace("-- RECORDINGS", "\n".join(rows)))

    def test_input_binding_and_candidate_handling(self):
        raw = (EXAMPLES / "good.json").read_bytes()
        reversed_data = json.loads(raw, object_pairs_hook=lambda xs: dict(reversed(xs)))
        compact = json.dumps(reversed_data, separators=(",", ":")).encode()
        result, one = replay(raw)
        other, two = replay(compact)
        self.assertEqual(result, other)
        self.assertEqual(one.split(b"\n", 1)[1], two.split(b"\n", 1)[1])
        self.assertNotEqual(one, two)
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "executed"
            fake = one + f'\n#eval IO.FS.writeFile "{marker}" "unexpected"\n'.encode()
            for data, proof in [(raw + b"\n", one), (compact, one), (raw, two), (raw, fake), (raw, one[:-1])]:
                with self.assertRaisesRegex(ValueError, "certificate mismatch"):
                    replay(data, proof)
            self.assertFalse(marker.exists())

    def test_fail_closed(self):
        raw = (EXAMPLES / "good.json").read_bytes()
        for blob in (b"", raw + b"{}", raw[:-2], b'{"schema":null,' + raw[1:],
                     b'{"extra":Infinity}', b'{"extra":NaN}', b'{"rate":0.0}', b"\xff", b"[]", b"null"):
            with self.assertRaises(ValueError):
                replay(blob)
        for mutate in [
            lambda d: d.update(unexpected=True),
            lambda d: d.update(schema=1),
            lambda d: d.pop("provider"),
            lambda d: d["provider"].update(input=MAX_RATE + 1),
            lambda d: d["retail"].update(input=True),
            lambda d: d.update(attempts=[]),
            lambda d: d.update(statement=d["statement"] * MAX_ROWS),
            lambda d: d["attempts"][0].update(tenant=-1),
            lambda d: d["attempts"][0].update(stop="false"),
            lambda d: d["attempts"][0].update(delivered=1),
            lambda d: d["attempts"][0].update(id="0\n#eval 1"),
            lambda d: d["attempts"][1]["usage"].update(total_tokens=2**31),
            lambda d: d["attempts"][1]["usage"]["prompt_tokens_details"].update(extra=1),
            lambda d: d["statement"][0]["usage"].pop("prompt_tokens_details"),
            lambda d: d["statement"][0].update(usage=None),
            lambda d: d["ledger"][0].update(amount=2**63),
            lambda d: d["ledger"][0].update(request=False),
            lambda d: d["ledger"][0].update(note="spurious"),
        ]:
            data = fixture()
            mutate(data)
            with self.assertRaises(ValueError):
                issue(data)

    def test_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("good", "bad"):
                raw = EXAMPLES / "source" / name
                source = Path(tmp) / name
                shutil.copytree(raw, source)
                self.assertEqual(read_window(source), fixture(name))
                output = Path(tmp) / (name + ".json")
                proc = run("export.py", source, output)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(output.read_bytes(), (EXAMPLES / (name + ".json")).read_bytes())
                self.assertEqual(run("export.py", source, output).returncode, 2)
                csv = source / "statement.csv"
                before = csv.read_bytes()
                for altered in [before.replace(b",cached_tokens", b",prompt_tokens"),
                                before.replace(b"1280000", b"1.28e06"), before + b"10,3,4\n"]:
                    csv.write_bytes(altered)
                    with self.assertRaises(ValueError):
                        read_window(source)
                csv.write_bytes(before)
                gateway = source / "attempts.jsonl"
                gateway.write_bytes(b'{"request":3,' + gateway.read_bytes()[1:])
                with self.assertRaises(ValueError):
                    read_window(source)

    def test_retry_across_windows(self):
        left = EXAMPLES / "source/good"
        right = EXAMPLES / "source/reopened"
        next_window = read_window(right)
        self.assertTrue(diagnose(next_window)["accepted"])
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "merged.json"
            proc = run("export.py", left, output, "--then", right)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            merged = append(read_window(left), next_window)
            self.assertEqual(output.read_bytes(), canonical(merged))
            r, _ = replay(output.read_bytes())
            self.assertFalse(r["accepted"])
            self.assertEqual(r["conflict"], dict(earlierAttempt=13, earlierIndex=2,
                             laterAttempt=14, laterIndex=3, rule="retryAfterDelivery"))
            self.assertIsNone(r["retailDueNanoUSD"])
        next_window["provider"]["input"] += 1
        with self.assertRaisesRegex(ValueError, "different rates"):
            append(read_window(left), next_window)

    def test_interventions_in_kernel(self):
        cases = []
        for mutate in (
            lambda t: t["attempts"].reverse(),                            # retry after delivery
            lambda t: t["attempts"][0].update(tenant=9),                  # retry drift
            lambda t: t["attempts"][1].update(id=11),                     # reused physical ID
            lambda t: t["attempts"][1].update(stop=False),
            lambda t: t["attempts"][1].update(usage=None),
            lambda t: t["attempts"][1]["usage"].update(total_tokens=0),
            lambda t: t["attempts"][1]["usage"]["prompt_tokens_details"].update(cached_tokens=1500),
            lambda t: t["statement"][1].update(amount=960001),
            lambda t: t["statement"][1]["usage"].update(total_tokens=2000),
            lambda t: t["statement"].append(t["statement"][1]),
            lambda t: t["statement"].append(dict(t["statement"][1], attempt=555)),
            lambda t: t["ledger"][0].update(tenant=999),
            lambda t: t["ledger"][0].update(attempt=11),                  # charge an abandoned attempt
            lambda t: t["ledger"][0].update(amount=1920001),
            lambda t: t["ledger"].append(t["ledger"][1]),
            lambda t: t["ledger"].clear(),
            lambda t: t["retail"].update(cached=3000),                    # charge cache at full price
            lambda t: t["provider"].update(output=8001),
        ):
            changed = fixture()
            mutate(changed)
            cases.append((changed, "mismatch"))
        same_price = fixture()
        # Replace one output token with four extra uncached input tokens.
        same_price["statement"][1]["usage"].update(prompt_tokens=1156, completion_tokens=23, total_tokens=1179)
        self.assertEqual(diagnose(same_price)["badExpenses"], [12])
        cases.append((same_price, "mismatch"))
        both = fixture("pending")
        both["ledger"].clear()
        cases.append((both, "mismatch"))
        for sub in ([], [0], [1], [2], [0, 1], [1, 2], [0, 2]):
            change = fixture()
            change["statement"] = [change["statement"][i] for i in sub]
            cases.append((change, "pending"))
        batch(cases)

    def test_permutations(self):
        # Physical chronology is significant. The statement and ledger may arrive in any order.
        cases = []
        for order in itertools.permutations(range(3)):
            for reverse in [False, True]:
                data = fixture()
                data["statement"] = [data["statement"][i] for i in order]
                if reverse:
                    data["ledger"].reverse()
                cases.append((data, "closed"))
            data = fixture()
            data["attempts"] = [data["attempts"][i] for i in order]
            cases.append((data, "closed" if order.index(0) < order.index(2) else "mismatch"))
        batch(cases)

    def test_integer_and_delivery_edges(self):
        cases = []
        for prompt, cached, output, rate in [(0, 0, 0, 0), (1, 1, 0, 11), (1, 0, 1, 7),
                                              (MAX_COUNT, MAX_COUNT, 0, MAX_RATE)]:
            data = fixture("baseline")
            for which in ("provider", "retail"):
                data[which] = dict(input=0, cached=rate, output=rate)
            a, e, c = [data[k][0] for k in ("attempts", "statement", "ledger")]
            a["id"] = e["attempt"] = c["attempt"] = 2**63 - 1
            a["usage"] = e["usage"] = dict(prompt_tokens=prompt, completion_tokens=output,
                                             total_tokens=prompt + output,
                                             prompt_tokens_details=dict(cached_tokens=cached))
            e["amount"] = c["amount"] = (cached + output) * rate
            cases.append((data, "closed"))
        undelivered = fixture("baseline")
        undelivered["attempts"][0]["delivered"] = False
        undelivered["ledger"].clear()
        cases.append((undelivered, "closed"))
        invalid = deepcopy(undelivered)
        invalid["ledger"] = fixture("baseline")["ledger"]
        cases.append((invalid, "mismatch"))
        batch(cases)

    def test_full_window(self):
        full = max_window()
        observed, _ = replay(canonical(full))
        self.assertEqual(observed["attempts"], MAX_ROWS)
        self.assertEqual(observed["providerObservedNanoUSD"], MAX_ROWS * 640000)
        self.assertTrue(observed["accepted"])
        full["ledger"].append(full["ledger"][0])
        with self.assertRaises(ValueError):
            validate(full)


if __name__ == "__main__":
    unittest.main(verbosity=2)
