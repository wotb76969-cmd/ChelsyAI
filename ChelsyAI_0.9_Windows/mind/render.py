"""Render server-validated structures in a separate short-lived process."""

import json
import os
import sys
import subprocess
import tempfile
from pathlib import Path
from dataclasses import asdict


def child():
    if sys.platform.startswith("linux"):
        import resource

        for kind, n in [
            (resource.RLIMIT_CPU, 20),
            (resource.RLIMIT_FSIZE, 26 * 1024**2),
            (resource.RLIMIT_AS, 1024**3),
        ]:
            resource.setrlimit(kind, (n, n))

    def restrict(event, args):
        if event.startswith(("socket.", "subprocess.", "os.system", "os.exec")):
            raise PermissionError()

    sys.addaudithook(restrict)
    from mind.artifacts.builder import ArtifactSpec, build_artifact

    spec = ArtifactSpec(**json.loads(sys.stdin.buffer.read(500000)))
    built = build_artifact(spec, Path.cwd(), basename="result")
    if spec.format == "pdf":
        from pypdf import PdfReader

        if len(PdfReader(built.path).pages) != len(spec.sections):
            raise ValueError("overflow")


def render(spec):
    cmd = [sys.executable]
    if getattr(sys, "frozen", False):
        cmd += ["--render"]
    else:
        cmd += ["-B", "-m", "mind.render"]
    with tempfile.TemporaryDirectory(prefix="chelsy-") as td:
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper() in ("SYSTEMROOT", "WINDIR", "PATH", "LANG", "LD_LIBRARY_PATH", "PYTHONPATH")
        }
        env["PYTHONPATH"] = (
            str(Path(__file__).resolve().parents[1]) + os.pathsep + env.get("PYTHONPATH", "")
        )
        env.update(HOME=td, USERPROFILE=td, TEMP=td, TMP=td, TMPDIR=td, OPENBLAS_NUM_THREADS="1")
        subprocess.run(
            cmd,
            cwd=td,
            env=env,
            input=json.dumps(asdict(spec), ensure_ascii=False).encode(),
            timeout=35,
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return (Path(td) / ("result." + spec.format)).read_bytes()


if __name__ == "__main__":
    child()
