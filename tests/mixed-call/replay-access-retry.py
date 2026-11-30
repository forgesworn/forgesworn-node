"""Replay the same signed-access retry cases on both recorded KithMoot source revisions."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

BASELINE = "2918b0d35cb7dc26ed6921f8bc1f8152c97f690a"
CANDIDATE = "1c48f83ea6f601e9c4df3009958fbb354dab535d"
SPEC = "app/src/node-room-runtime.test.ts"
FILES = ("src", "app/src", "packages", "test/relay-dials-setup.ts", "package.json", "vitest.config.ts")


def replay(checkout, deps, revision, spec, matrix):
    with tempfile.TemporaryDirectory(prefix="kith-node-access-ab-") as tmp:
        repo = Path(tmp)
        with tempfile.TemporaryFile() as archive:
            subprocess.run(["git", "-C", checkout, "archive", revision, *FILES], stdout=archive, check=True)
            archive.seek(0)
            subprocess.run(["tar", "-xf", "-", "-C", repo], stdin=archive, check=True)
        modules = repo / "node_modules"
        modules.mkdir()
        for package in deps.iterdir():
            if not package.name.startswith("."):
                (modules / package.name).symlink_to(package)

        def run_test(contents, pattern):
            (repo / SPEC).write_bytes(contents)
            return subprocess.run(
                ["node", deps / "vitest/vitest.mjs", "run", SPEC, "--maxWorkers=1", "--reporter=verbose", "-t", pattern],
                cwd=repo, env={**os.environ, "NO_COLOR": "1"}, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            )

        regression = run_test(spec, "honours the right retry")
        results = {}
        for endpoint in ("access", "credentials"):
            label = "honours the right retry when " + endpoint + " failed"
            for line in regression.stdout.splitlines():
                if label in line and ("✓" in line or "×" in line):
                    results[endpoint] = "pass" if "✓" in line else "fail"
        expected = {"access": "fail" if revision == BASELINE else "pass", "credentials": "pass"}
        if results != expected or regression.returncode != int(revision == BASELINE):
            sys.stderr.write(regression.stdout)
            raise RuntimeError("The regression did not reproduce the recorded outcome")
        matrix_run = run_test(matrix, "phase trace")
        if matrix_run.returncode:
            sys.stderr.write(matrix_run.stdout)
            raise RuntimeError("The phase trace failed")
        trace = [json.loads(line.split("ABTRACE ", 1)[1]) for line in matrix_run.stdout.splitlines() if "ABTRACE {" in line]
        combinations = {(r["mode"], r["phase"]) for r in trace}
        if len(trace) != 9 or combinations != {(m, p) for m in ("lost-access", "access-429", "turn-429") for p in (1000, 2000, 4000)}:
            raise RuntimeError("Expected all nine mode and phase combinations")
        failure = next((line.strip() for line in regression.stdout.splitlines() if "AssertionError:" in line), None)
        return {"regressionExit": regression.returncode, "regression": results, "regressionFailure": failure, "trace": trace}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kithmoot", type=Path, help="KithMoot Git checkout containing both recorded revisions")
    parser.add_argument("node_modules", type=Path, help="Dependencies installed from the candidate lockfile")
    args = parser.parse_args()
    checkout = args.kithmoot.resolve(strict=True)
    deps = args.node_modules.resolve(strict=True)
    spec = subprocess.check_output(["git", "-C", checkout, "show", CANDIDATE + ":" + SPEC])
    matrix = spec + Path(__file__).with_name("access-retry-cases.ts.fixture").read_bytes()
    print(json.dumps({
        "vitest": json.loads((deps / "vitest/package.json").read_text())["version"],
        "node": subprocess.check_output(["node", "-v"], text=True).strip(),
        "specSha256": hashlib.sha256(spec).hexdigest(), "matrixSpecSha256": hashlib.sha256(matrix).hexdigest(),
        "arms": {rev: replay(checkout, deps, rev, spec, matrix) for rev in (BASELINE, CANDIDATE)},
    }, indent=2))
