"""Run a trusted finite TLA+ evaluation with a pinned TLC release."""

import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import time

from delivery_assurance import GateParser, positive_int, report


TLC_SHA256 = "05d7411488abe0abaa2a9f6c8cbb2a1cfa5003e25775b3b8e4c80999bb32f63e"
VIOLATIONS = {11, 12, 13, 14}  # TLC 1.8.0 deadlock, safety, liveness and assertion.


def main(argv=None):
    parser = GateParser(description=__doc__, allow_abbrev=False)
    for name in ("model", "config", "jar", "log-dir"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--java", default="java")
    parser.add_argument("--timeout", type=positive_int, default=60)
    args = parser.parse_args(argv)
    started = time.monotonic()
    log = None
    status, detail = 2, ""
    try:
        log, code = run(args)
        status, detail = classify(code)
    except (OSError, ValueError) as exc:
        detail = str(exc)
    message = f"{detail} ({time.monotonic() - started:.2f}s)"
    if status == 0:
        print(f"{args.model.name} pass - {message} (log {log})")
    else:
        report(args.model.name, status, message, log)
    return status


def classify(code):
    if code == 0:
        return 0, "TLC completed (exit 0)"
    if code in VIOLATIONS:
        return 1, f"TLC found a violation (exit {code})"
    if code is None:
        return 2, "TLC timed out"
    return 2, f"TLC failed (exit {code})"


def run(args):
    with args.jar.open("rb") as jar:
        if hashlib.file_digest(jar, "sha256").hexdigest() != TLC_SHA256:
            raise ValueError("TLC JAR digest does not match the pinned 1.8.0 release")
    model = args.model.resolve(strict=True)
    config = args.config.resolve(strict=True)
    args.log_dir.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix="tlc-", dir=args.log_dir)).resolve()
    log = run_dir / "tlc.log"
    java = str(Path(args.java).resolve()) if os.sep in args.java else args.java
    command = [
        java, "-cp", str(args.jar.resolve()), "tlc2.TLC", "-noGenerateSpecTE", "-workers", "1",
        "-metadir", str(run_dir / "states"), "-config", str(config), str(model),
    ]
    with log.open("wb") as stream:
        try:
            result = subprocess.run(
                command, cwd=model.parent, stdout=stream, stderr=subprocess.STDOUT,
                timeout=args.timeout, check=False,
            )
        except subprocess.TimeoutExpired:
            return log, None
        except OSError as exc:
            stream.write(str(exc).encode())
            return log, 2
    return log, result.returncode
