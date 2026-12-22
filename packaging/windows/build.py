"""Build the offline x64 installer from a clean InternAgent release checkout."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

HERE = Path(__file__).resolve().parent
VERSION = "0.2.0"
FILES = {
    "nsis.7z": ("https://github.com/electron-userland/electron-builder-binaries/releases/download/nsis-3.0.4.1/nsis-3.0.4.1.7z",
                "9877DF902530F96357D13A7A31AE2B9DF67F48B11FFC9A1700A7C961574EC5FA"),
    "python.zip": ("https://www.python.org/ftp/python/3.14.4/python-3.14.4-embed-amd64.zip",
                   "CDA80A9B1E75C0F1B4F9872CA1B417F0D19BCE32FACC811AEA9180E70FAD5FB9"),
    "bun-license.txt": ("https://raw.githubusercontent.com/oven-sh/bun/bun-v1.4.5/LICENSE.md",
                        "362FE32C954EC829240BD7429C53D705EEF08C6BFA45FFC2D02005F857CBA4DD"),
    "node-license.txt": ("https://raw.githubusercontent.com/nodejs/node/v26.15.1/LICENSE",
                         "1566D3E45EF9276DDBF693D9EB7E4FA60D25261C13F9FEEBB800158294D88CC8"),
}
WHEELS = {
    "greenlet-3.5.6-cp314-cp314-win_amd64.whl": "F8F0BD690E1A41294AC87905E8121C81A3761EC2583C768F13467428606C8C7A",
    "playwright-1.66.1-py3-none-win_amd64.whl": "DA81808829484D9986F571D8CF85781D12E9D747E44A77C2BC2ABD5AE13E31DB",
}


def digest(path):
    with path.open("rb") as stream:
        sha = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(block)
        return sha.hexdigest()


def verify(path, expected):
    if digest(path).upper() != expected:
        raise RuntimeError(f"Unexpected SHA256 for {path.name}")


def prepare_runtime(tools, runtime):
    tools.mkdir(parents=True, exist_ok=True)
    for name, (url, expected) in FILES.items():
        target = tools / name
        if not target.exists():
            pending = target.with_suffix(".part")
            urllib.request.urlretrieve(url, pending)
            verify(pending, expected)
            pending.replace(target)
        verify(target, expected)
    if not all((tools / name).is_file() for name in WHEELS):
        subprocess.run([sys.executable, "-m", "pip", "download", "--only-binary=:all:", "--platform",
                        "win_amd64", "--python-version", "3.14", "--dest", str(tools),
                        "playwright==1.66.1", "greenlet==3.5.6"], check=True)
    for name, expected in WHEELS.items():
        verify(tools / name, expected)
    for name in ("python.zip", *WHEELS):
        with zipfile.ZipFile(tools / name) as archive:
            archive.extractall(runtime)
    # An explicit isolated module path keeps the user's Python packages out.
    (runtime / "python314._pth").write_text("python314.zip\n.\n../automation\n", encoding="ascii")
    bun = Path(shutil.which("bun.exe") or "bun.exe").resolve(strict=True)
    verify(bun, "E06AD0864463C68892AE71A2A64AF7EAE1585CAC5DD9B80BC042F45605587CB1")
    shutil.copyfile(bun, runtime / "bun.exe")
    for name in ("node-license.txt", "bun-license.txt"):
        shutil.copyfile(tools / name, runtime / name)
    node = runtime / "playwright/driver/node.exe"
    if subprocess.check_output([str(node), "--version"], text=True).strip() != "v26.15.1":
        raise RuntimeError("Check Node.js version and bundled license")


def copy_app(project, app):
    paths = subprocess.check_output(["git", "ls-files", "-z"], cwd=project).decode().split("\0")
    for name in paths:
        path = Path(name)
        if "tests" in path.parts or name.endswith(".test.ts"):
            continue
        if not (name in {"LICENSE", "automation/profile/discovery.example.json",
                         "automation/profile/profile.example.json", "automation/campus_sources.json",
                         "automation/sync_seen.ts", "automation/campus_search.ts"}
                or (name.startswith("automation/apply_bot/") and path.suffix == ".py")
                or (name.startswith(".agents/skills/") and
                    (path.suffix == ".ts" or path.name in {"package.json", "companies.example.json", "LICENSE.career-ops"}))):
            continue
        src = project / name
        if src.is_symlink() or not src.resolve().is_relative_to(project):
            raise ValueError(name)
        (app / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, app / name)
    for name in ["automation/apply_bot/dashboard.py", "automation/apply_bot/desktop.py",
                 "automation/profile/discovery.example.json", "automation/campus_sources.json"]:
        if not (app / name).is_file():
            raise RuntimeError("Build from a clean release checkout containing " + name)


def copy_web(web, dest):
    out = web / ".next"
    shutil.copytree(out / "standalone", dest)
    shutil.copytree(out / "static", dest / ".next/static")
    shutil.copytree(web / "public", dest / "public", dirs_exist_ok=True)
    for file in (dest / "server.js", dest / ".next/required-server-files.json"):
        text = file.read_text("utf8").replace(json.dumps(str(web)), '"."')
        file.write_text(text, encoding="utf8")
    notices = []
    for package in (dest / "node_modules").rglob("package.json"):
        folder = web / package.parent.relative_to(dest)
        for license_file in folder.glob("LICENSE*"):
            if license_file.is_file():
                notices.append(str(folder.relative_to(web)) + "\n" + license_file.read_text("utf8", errors="replace"))
    (dest / "ThirdPartyNotices.txt").write_text("\n\n".join(notices), encoding="utf8")


def package(work, app, output):
    manifest = work / "uninstall.nsh"
    with manifest.open("w", encoding="utf-8-sig") as f:
        for path in sorted(app.rglob("*"), reverse=True):
            relative = str(path.relative_to(app))
            if any(c in relative for c in '$"*?') or path.name.startswith(".env"):
                raise ValueError(relative)
            command = "RMDir" if path.is_dir() else "Delete"
            f.write(f'{command} "$INSTDIR\\{relative}"\n')
    compiler = work / "nsis"
    compiler.mkdir()
    subprocess.run(["tar", "-xf", str(work.parent / "tools/nsis.7z"), "-C", str(compiler)], check=True)
    script = work / "installer.nsi"
    script.write_text((HERE / "installer.nsi").read_text("utf8"), encoding="utf-8-sig")
    result = work / output.name
    subprocess.run([str(compiler / "makensis.exe"), "/V2", f"/DOUTPUT={result}",
                    f"/DPAYLOAD={app}", f"/DMANIFEST={manifest}", f"/DVERSION={VERSION}", str(script)], check=True)
    # Copy into the output directory so the installer inherits its ordinary file permissions.
    checksum = digest(result)
    pending = output.parent / (work.name + ".tmp")
    with result.open("rb") as src, pending.open("xb") as dest:
        shutil.copyfileobj(src, dest)
    verify(pending, checksum.upper())
    pending.replace(output)
    output.with_suffix(".exe.sha256").write_text(f"{checksum}  {output.name}\n", encoding="ascii")
    print(output, output.stat().st_size, checksum)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=HERE.parents[1])
    parser.add_argument("--built-web", type=Path, help="Use a prebuilt standalone dashboard")
    args = parser.parse_args()
    project = args.project.resolve()
    out = HERE.parents[1] / "dist"
    builds = out / "windows-build"
    builds.mkdir(parents=True, exist_ok=True)
    web = (args.built_web or project / "automation/dashboard").resolve()
    if not args.built_web:
        env = dict(os.environ, INTERNAGENT_STANDALONE="1", NEXT_TELEMETRY_DISABLED="1",
                   NEXT_PUBLIC_API_BASE="http://127.0.0.1:8765")
        for cmd in (["ci", "--ignore-scripts", "--no-fund", "--no-audit"], ["run", "build"]):
            subprocess.run(["npm.cmd", *cmd], cwd=web, env=env, check=True)
    work = Path(tempfile.mkdtemp(dir=builds, prefix="bundle-"))
    app = work / "payload"
    print("Staging in", work, flush=True)
    copy_app(project, app)
    prepare_runtime(builds / "tools", app / "runtime")
    copy_web(web, app / "automation/dashboard")
    compiler = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    subprocess.run([str(compiler), "/nologo", "/target:winexe", "/platform:x64", "/codepage:65001",
                    "/optimize+", "/out:" + str(app / "InternAgent.exe"), str(HERE / "Launcher.cs")], check=True)
    package(work, app, out / f"InternAgent-Setup-{VERSION}-win-x64.exe")


if __name__ == "__main__":
    main()
