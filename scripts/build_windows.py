"""Build the portable, synthetic-only Windows demo from an installed environment."""
from __future__ import annotations

import os
from importlib.metadata import distribution
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "dist"
APP = OUT / "OSINT"
FILES = """
ai_classifier.py config.py console_utils.py dashboard.css database.py identity_matcher.py
lab_view.py link_graph.py local_identity_review.py maigret_integration.py maintenance.py
model_artifacts.py model_lab.py nlp_search_engine.py pdf_report.py presentation.py
qwen_identity.py security_analyzer.py sherlock_integration.py snoop_integration.py
spiderfoot_integration.py streamlit_app.py system_view.py telegram_service.py
.streamlit/config.toml scripts/check_demo.py scripts/check_profile_links.py
scripts/holdout.py scripts/train_identity_matcher.py
docs/identity_challenge_results.json docs/identity_extended_results.json
docs/identity_synthetic_results.json docs/holdout_predictions.json docs/holdout_predictions_v5.json
tests/fixtures/identity_challenge.csv tests/fixtures/identity_extended_synthetic.csv
tests/fixtures/identity_synthetic.csv
""".split()


DEMO_TEST = '''from streamlit.testing.v1 import AppTest
app = AppTest.from_string("""
import sys
from unittest.mock import patch
from streamlit_app import main
with patch.object(sys, 'argv', ['streamlit_app.py','--demo']):
    main()
""", default_timeout=45).run()
assert not app.exception, app.exception
for title in app.radio(key="demo_nav").options:
    app.radio(key="demo_nav").set_value(title).run()
    print(title, len(app.exception),len(app.error),flush=True)
    assert not app.exception and not app.error, (app.exception,app.error)
'''


def packages():
    queue = [Requirement(line) for line in (ROOT / "requirements-demo.txt").read_text().splitlines()
             if line and not line.startswith("#")]
    seen = set()
    resolved = {}
    while queue:
        req = queue.pop()
        name = canonicalize_name(req.name)
        if name not in resolved:
            resolved[name] = distribution(name)
        dist = resolved[name]
        if not req.specifier.contains(dist.version, prereleases=True):
            raise RuntimeError(f"Need {req}, found {dist.version}")
        for extra in {""} | req.extras:
            if (name, extra) in seen:
                continue
            seen.add((name, extra))
            for child in map(Requirement, dist.requires or ()):
                if not child.marker or child.marker.evaluate({"extra": extra}):
                    queue.append(child)
    return resolved


def runtime(dest):
    base = Path(sys.base_prefix)
    dest.mkdir()
    for path in [base / "python.exe", base / "LICENSE.txt", *base.glob("*.dll")]:
        shutil.copyfile(path, dest / path.name)
    ignore = shutil.ignore_patterns("site-packages", "__pycache__", "*.pyc", "test", "tests",
                                    "ensurepip", "idlelib", "venv", "config-*.py", "*.pdb")
    for folder in ("Lib", "DLLs"):
        shutil.copytree(base / folder, dest / folder, ignore=ignore)
    site = dest / "Lib" / "site-packages"
    manifest = []
    for name, dist in sorted(packages().items()):
        print(name, dist.version, flush=True)
        manifest.append(f"{name}=={dist.version}")
        if not dist.files:
            raise RuntimeError(f"No installed file list for {name}")
        for entry in dist.files:
            path = Path(entry)
            if path.anchor or ".." in path.parts or path.suffix in {".pyc", ".pyo"}:
                continue
            # numpy.testing imports the NA sentinel used by scikit-learn at runtime.
            if "__pycache__" in path.parts:
                continue
            if {"tests", "test"} & set(path.parts) and path.as_posix() != "numpy/_core/tests/_natype.py":
                continue
            if path.name in {"direct_url.json", "uv_cache.json", "uv_build.json", "RECORD"}:
                continue
            target = site / path
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(dist.locate_file(entry), target)
    (dest / "packages.txt").write_text("\n".join(manifest) + "\n", encoding="utf-8")


def build():
    if sys.platform != "win32" or sys.maxsize < 2**32:
        raise SystemExit("Use 64-bit Windows Python.")
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    if not compiler.is_file():
        raise SystemExit("Install the .NET Framework 4 compiler.")
    if (OUT / "OSINT-Windows.zip").exists():
        raise FileExistsError("Keep the previous archive in a separate directory before building.")
    APP.mkdir(parents=True, exist_ok=False)
    runtime(APP / "runtime")
    assemble(compiler)


def assemble(compiler):
    for path in FILES:
        target = APP / "app" / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / path, target)
    exe = APP / "OSINT.exe"
    icon = OUT / "osint.ico"
    maker = OUT / "MakeIcon.exe"
    flags = [str(compiler), "/nologo", "/codepage:65001", "/optimize+", "/r:System.Drawing.dll"]
    subprocess.run([*flags, f"/out:{maker}", ROOT / "windows/MakeIcon.cs"], check=True)
    subprocess.run([maker, icon], check=True)
    subprocess.run([*flags, "/target:winexe", "/platform:x64", "/r:System.Windows.Forms.dll",
                    f"/win32icon:{icon}", f"/out:{exe}", ROOT / "windows/Launcher.cs"], check=True)
    subprocess.run([APP / "runtime/python.exe", "-B", "-E", "-s", "-X", "utf8", "-c", DEMO_TEST],
                   cwd=APP / "app", check=True, timeout=180)
    subprocess.run([exe, "--check"], cwd=OUT, check=True, timeout=120)
    archive = OUT / "OSINT-Windows.zip"
    with zipfile.ZipFile(archive, "x", zipfile.ZIP_DEFLATED, compresslevel=5) as z:
        for path in sorted(APP.rglob("*")):
            if path.is_file():
                z.write(path, path.relative_to(OUT))
    print(archive)


if __name__ == "__main__":
    build()
