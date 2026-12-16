"""Run from ChelsyAI_0.9_Windows with the installed Python dependencies on sys.path."""

import hashlib
import json
import platform
from importlib.metadata import distribution
from pathlib import Path

import yaml
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def component(name, version, kind="library", **extra):
    return dict(type=kind, name=name, version=version, **extra)


def prop(name, value):
    return dict(name="chelsy:" + name, value=str(value))


def hashes(digest):
    return [dict(alg="SHA-256", content=digest)]


def inventory():
    reqs = Path("requirements.txt")
    pub = Path("../Android_Client/pubspec.lock")
    pending = [(Requirement(line), "") for line in reqs.read_text().splitlines() if line.strip()]
    components, seen = {}, set()
    while pending:
        r, parent_extra = pending.pop()
        if r.marker and not r.marker.evaluate({"extra": parent_extra}):
            continue
        name = canonicalize_name(r.name)
        dist = distribution(name)
        assert dist.version in r.specifier, r
        record = dist.read_text("RECORD")
        license_text = (
            dist.metadata.get("License-Expression")
            or dist.metadata.get("License")
            or " | ".join(
                x.split(" :: ")[-1]
                for x in dist.metadata.get_all("Classifier", [])
                if x.startswith("License :: ")
            )
            or "NOASSERTION"
        )
        props = [prop("license-metadata", license_text.splitlines()[0][:220])]
        if record:
            props.append(prop("record-text-sha256", hashlib.sha256(record.encode()).hexdigest()))
        components[name] = component(
            name, dist.version, purl=f"pkg:pypi/{name}@{dist.version}", properties=props
        )
        for extra in {""} | r.extras:
            if (name, extra) not in seen:
                seen.add((name, extra))
                pending.extend((Requirement(dep), extra) for dep in dist.requires or [])
    result = list(components.values())
    for name, info in yaml.safe_load(pub.read_text())["packages"].items():
        if info["source"] != "hosted":
            continue
        version = info["version"]
        result.append(
            component(
                name,
                version,
                purl=f"pkg:pub/{name}@{version}",
                hashes=hashes(info["description"]["sha256"]),
                properties=[prop("license-metadata", "NOASSERTION")],
            )
        )
    for path, license_text in [
        ("training/datasets/router_weights_v1.json", "synthetic-internal, see ROUTER_DATASET_MANIFEST.json"),
        ("assets/fonts/DejaVuSans.ttf", "assets/fonts/DejaVu-LICENSE.txt"),
        (
            "../Android_Client/fonts/JetBrainsMono-Regular.ttf",
            "Android_Client/fonts/JetBrainsMono-LICENSE.txt",
        ),
        ("requirements.txt", "project"),
        ("../Android_Client/pubspec.lock", "project"),
    ]:
        result.append(
            component(
                Path(path).name,
                "0.9.4-bundle",
                "file",
                hashes=hashes(sha(Path(path))),
                properties=[prop("license-reference", license_text)],
            )
        )
    print(len(components), "Python distributions,", len(result), "components total")
    return dict(
        bomFormat="CycloneDX",
        specVersion="1.5",
        version=1,
        metadata=dict(
            component=component("ChelsyAI", "0.9.4", "application"),
            properties=[
                prop("environment", platform.platform() + " Python " + platform.python_version()),
                prop(
                    "scope",
                    "Python installed dependency closure and hosted pub.lock entries. "
                    "RECORD text digests identify installation manifests, not wheels. "
                    "No external LLM, SDKs, Gradle/CocoaPods, signed release or OS inventory.",
                ),
            ],
        ),
        components=sorted(result, key=lambda x: x["name"]),
    )


if __name__ == "__main__":
    Path(__file__).with_name("sbom.json").write_text(
        json.dumps(inventory(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
