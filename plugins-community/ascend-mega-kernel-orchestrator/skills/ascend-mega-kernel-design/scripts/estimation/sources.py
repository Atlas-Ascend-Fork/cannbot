# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Discover trusted tools and publish validated, isolated snapshots."""

import contextlib
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from .records import file_hash, read_json, write_json

SUBDIR = "ops/ops-theoretical-performance-estimation"
ORIGIN = "https://gitcode.com/cann/cannbot-skills"
MIRROR = "https://github.com/hicann/cannbot-skills"
GITCODE_API = "https://gitcode.com/api/v5/repos/cann/cannbot-skills"
GITHUB_API = "https://api.github.com/repos/hicann/cannbot-skills"
PYPI = "https://pypi.org/pypi"
WHEEL_MIRROR = "https://repo.huaweicloud.com/repository/pypi"
BASELINE = "5549bcfce160498a481af2f59d4925896f146c57"
PROFILES = {"physical": "0.3.3", "vf_stream": "0.3.4.dev2"}
VECTOR_FILES = (
    "scripts/evaluate_a5_vector_roofline.py",
    "references/hardware/ascend950pr.json",
    "references/vector_instruction_types.json",
)
TTL = 24 * 3600
MAX_ARCHIVE = 120 * 1024 * 1024
SHA = re.compile("[0-9a-f]{40}")
VERSION = re.compile("[0-9]+(?:\\.[0-9]+)+(?:\\.dev[0-9]+)?")
SCRIPT = Path(__file__).resolve().parent


def command(args, timeout=30, data=None, cwd=None):
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"}
    # Archive only fetched objects, without implicit network access.
    if args[0] == "git" and "fetch" not in args:
        env.update(GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="")
    return subprocess.run(
        [str(part) for part in args],
        input=data,
        capture_output=True,
        timeout=timeout,
        check=True,
        cwd=cwd,
        env=env,
    )


def message(error):
    if isinstance(error, subprocess.CalledProcessError):
        raw = (error.stderr or error.stdout or b"").decode("utf-8", errors="replace")
        return (
            raw.replace("\x00", "").strip().splitlines()[-1][:500]
            if raw.strip("\x00 \r\n")
            else str(error)
        )
    return str(error)


def windows_linux(args, data=None, timeout=120):
    def map_path(path):
        raw = command(
            ["wsl.exe", "--exec", "wslpath", "-a", "-u", path.resolve().as_posix()], 15
        ).stdout
        return raw.decode("utf-8").strip()

    return command(
        [
            "wsl.exe",
            "--exec",
            "python3",
            "-EsB",
            map_path(SCRIPT.parent / "estimate.py"),
            *[map_path(p) if isinstance(p, Path) else p for p in args],
        ],
        timeout,
        data,
    )


def fetch(url, limit=MAX_ARCHIVE, timeout=12):
    request = Request(url, headers={"User-Agent": "ascend-mega-kernel-design"})
    with urlopen(request, timeout=timeout) as response:
        final = urlparse(response.url)
        if final.scheme != "https" or final.hostname not in {
            "gitcode.com",
            "api.github.com",
            "github.com",
            "codeload.github.com",
            "pypi.org",
            "files.pythonhosted.org",
            "repo.huaweicloud.com",
        }:
            raise ValueError("untrusted release URL")
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("release response exceeds limit")
    return data


def metadata(url):
    return json.loads(fetch(url, 10 * 1024 * 1024))


def _lock_windows(file):
    import msvcrt

    if not file.tell():
        file.write(b"0")
        file.flush()
    file.seek(0)
    for _ in range(240):
        try:
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            break
        except OSError:
            time.sleep(0.25)
    else:
        raise TimeoutError("toolchain cache is busy")


def _lock_linux(file):
    import fcntl

    for _ in range(240):
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            time.sleep(0.25)
    else:
        raise TimeoutError("toolchain cache is busy")


@contextlib.contextmanager
def cache_lock(root):
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".publish.lock").open("a+b") as file:
        if os.name == "nt":
            _lock_windows(file)

        else:
            _lock_linux(file)

        yield


def extract_estimation(archive, target):
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:*") as tar:
        paths, total = set(), 0
        for item in tar:
            parts = PurePosixPath(item.name).parts
            unsafe = item.name.startswith("/") or "\\" in item.name
            if unsafe or ".." in parts or ":" in item.name:
                raise ValueError("unsafe archive path")
            at = next(
                (
                    i
                    for i in (0, 1)
                    if tuple(parts[slice(i, i + 2)]) == tuple(SUBDIR.split("/"))
                ),
                None,
            )
            if at is None or item.isdir():
                continue
            start = at + 2
            tail = parts[start:]
            if not tail or not item.isfile() or tail in paths:
                raise ValueError("duplicate, linked or special archive member")
            total += item.size
            if total > MAX_ARCHIVE or len(paths) > 10000:
                raise ValueError("estimation archive exceeds limits")
            paths.add(tail)
            output = target.joinpath(*tail)
            output.parent.mkdir(parents=True, exist_ok=True)
            with tar.extractfile(item) as source, output.open("xb") as dest:
                shutil.copyfileobj(source, dest)
    if not all((target / path).is_file() for path in VECTOR_FILES):
        raise ValueError("incomplete estimation directory")


def release_archives(root, revision):
    def official():
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            command(["git", "-C", tmp, "init", "-q"])
            command(
                [
                    "git",
                    "-C",
                    tmp,
                    "-c",
                    "credential.helper=",
                    "fetch",
                    "-q",
                    "--depth=1",
                    ORIGIN + ".git",
                    revision,
                ],
                65,
            )
            actual = (
                command(["git", "-C", tmp, "rev-parse", "FETCH_HEAD"])
                .stdout.decode()
                .strip()
            )
            if actual != revision:
                raise ValueError("official git returned a different commit")
            return command(
                ["git", "-C", tmp, "archive", "--format=tar", actual, SUBDIR], 30
            ).stdout

    return (
        official,
        lambda: fetch(
            f"https://codeload.github.com/hicann/cannbot-skills/tar.gz/{revision}"
        ),
    )


def vector_identity(path, version, variant=None):
    values = {name: file_hash(path / name) for name in VECTOR_FILES}
    hardware = read_json(path / VECTOR_FILES[1])
    return {
        "source": "CANN Vector Roofline evaluate_case",
        "version": version,
        "release": ORIGIN + "/tree/" + version + "/" + SUBDIR,
        "hardware": {
            "variant": variant,
            "sha256": values[VECTOR_FILES[1]],
            "instruction_sha256": values[VECTOR_FILES[2]],
        },
        "script_sha256": values[VECTOR_FILES[0]],
        "variants": hardware["variants"],
    }


def vector_probe(path):
    probe = r"""
import importlib.util, json, sys
from pathlib import Path
path = Path(sys.argv[1])
spec = importlib.util.spec_from_file_location("roofline", path/"scripts/evaluate_a5_vector_roofline.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
hw = json.loads((path/"references/hardware/ascend950pr.json").read_text())
ins = json.loads((path/"references/vector_instruction_types.json").read_text())
r = m.evaluate_case({"case_id":"interface", "active_vector_cores":1, "tile_count":1,
    "launch_floor_model":"none", "vector":{"instructions":[{"op":"Exp", "dtype":"fp32","elements":64}]}}, hw, ins)
assert 0 < r["vector_time_us"] < 10 and r["active_vector_cores"] == 1 and r["launch_floor_us"] == 0
assert r["hardware_variant"] == hw["default_variant"] and "instruction_breakdown" in r
print(json.dumps(r["vector_time_us"]))
"""
    return json.loads(command([sys.executable, "-IB", "-c", probe, path]).stdout)


def vector_compatibility(old, new):
    for name in VECTOR_FILES:
        if file_hash(old / name) != file_hash(new / name):
            return "execution script, hardware or instruction table changed; review semantics before adoption"
    return None


def verified_snapshot(path):
    manifest = read_json(path / "snapshot.json")
    if manifest["version"] != path.name:
        raise ValueError("cached vector version mismatch")
    for name in VECTOR_FILES:
        if (path / name).is_symlink() or file_hash(path / name) != manifest["sha256"][
            name
        ]:
            raise ValueError("cached vector identity mismatch")
    return vector_identity(path, manifest["version"])


def pypi_file(project, version, filename):
    if not VERSION.fullmatch(version):
        raise ValueError("invalid release version")
    result = metadata(f"{PYPI}/{project}/{version}/json")
    if result["info"]["version"] != version:
        raise ValueError("release metadata version mismatch")
    return next(
        item
        for item in result["urls"]
        if item["filename"] == filename and not item["yanked"]
    )


def wheel_filename(version):
    """Check the installer ABI without downloading anything or creating a venv."""
    system, arch = platform.system(), platform.machine()
    libc, release = platform.libc_ver()
    glibc = re.match(r"^(\d+)\.(\d+)", release)
    platform_ok = system == "Linux" and arch in {"x86_64", "aarch64"}
    libc_ok = libc == "glibc" and glibc and tuple(map(int, glibc.groups())) >= (2, 39)
    python_ok = platform.python_implementation() == "CPython" and (
        3,
        11,
    ) <= sys.version_info[:2] <= (3, 14)
    if not all((platform_ok, libc_ok, python_ok)):
        raise ValueError(
            f"OpModel {version} needs Linux x86_64/aarch64, glibc >= 2.39 and "
            f"CPython 3.11-3.14. Found {system} {arch}, {libc or 'unknown libc'} "
            f"{release}, {platform.python_implementation()} {platform.python_version()}."
        )
    abi = f"cp{sys.version_info.major}{sys.version_info.minor}"
    return f"opmodel-{version}-{abi}-{abi}-manylinux_2_39_{arch}.whl"


def _download_wheel(version, target):
    filename = wheel_filename(version)
    item = pypi_file("opmodel", version, filename)
    origin = urlparse(item["url"])
    if origin.hostname != "files.pythonhosted.org" or not origin.path.startswith(
        "/packages/"
    ):
        raise ValueError("untrusted wheel storage")
    wheelhouse = target / "wheels"
    wheelhouse.mkdir()
    url = WHEEL_MIRROR + origin.path
    wheel = wheelhouse / filename
    try:
        raw = fetch(url, item["size"], timeout=20)
    except OSError:
        raw = fetch(item["url"], item["size"], timeout=20)
    wheel.write_bytes(raw)
    if file_hash(wheel) != item["digests"]["sha256"]:
        raise ValueError("OpModel wheel SHA256 mismatch")
    return filename, item, wheelhouse, wheel


def install_wheels(version, target):
    filename, item, wheelhouse, wheel = _download_wheel(version, target)

    command([sys.executable, "-m", "venv", target / "venv"], 90)
    python = target / "venv/bin/python"
    pip = [python, "-Im", "pip", "--isolated", "--disable-pip-version-check"]
    download = [*pip, "download", "--only-binary=:all:", "--dest", wheelhouse]
    command(
        [
            *download,
            "--timeout",
            "12",
            "--retries",
            "1",
            "--index-url",
            WHEEL_MIRROR + "/simple",
            wheel,
        ],
        100,
    )
    hashes = {filename: item["digests"]["sha256"]}
    for dependency in wheelhouse.glob("*.whl"):
        if dependency == wheel:
            continue
        project, release, *_ = dependency.name.split("-")
        sha = pypi_file(project, release, dependency.name)["digests"]["sha256"]
        if sha != file_hash(dependency):
            raise ValueError(f"wheel SHA256 mismatch: {dependency.name}")
        hashes[dependency.name] = sha
    command(
        [
            *pip,
            "install",
            "--no-index",
            "--only-binary=:all:",
            "--find-links",
            wheelhouse,
            wheel,
        ],
        75,
    )
    write_json(target / "wheels.json", hashes)
    return python


def op_probe(python):
    raw = command([python, "-EsB", SCRIPT / "opmodel_backend.py", "probe"], 20).stdout
    return json.loads(raw)


def _check_installed_model(python, expected, capability):
    found = op_probe(python)
    if found["version"] != expected or not found[capability]:
        raise ValueError("installed wheel lacks reviewed capability")
    return found


class Toolchain:
    def __init__(self, root, offline=False, refresh=False, startup=False):
        self.root = root
        self.offline = offline
        self.refresh = refresh
        self.startup = startup
        self.allow_fallback = True
        self.notes = []
        self.selected = {}
        self.failures = {}

    def failure(self, capability, code, reason):
        self.failures[capability] = {
            "code": code,
            "reason": " ".join(reason.split())[:500],
        }

    def diagnostic(self, capability, identity):
        if identity:
            return {"code": "ready", "reason": f"Verified {identity['version']}"}
        if capability in self.failures:
            return self.failures[capability]
        name = (
            "Vector Roofline"
            if capability == "vector"
            else f"OpModel {PROFILES[capability]} ({capability})"
        )
        if self.offline:
            return {
                "code": "offline_missing",
                "reason": f"{name} unavailable locally. Offline mode skips downloads.",
            }
        return {
            "code": "unavailable",
            "reason": f"{name} unavailable after a recent check. Retry with --refresh.",
        }

    def state(self):
        try:
            state = read_json(self.root / "toolchain.lock.json")
            return state if isinstance(state, dict) else {}
        except (OSError, ValueError):
            return {}

    def vector(self):
        if "vector" in self.selected:
            return self.selected["vector"]
        result = None
        with cache_lock(self.root):
            state = self.state()
            result = self._local_vector(state)

            stale = time.time() - state.get("vector_checked", 0) > TTL
            if self.should_refresh(stale, result):
                result = self._remote_vector(result, state)
                if not result:
                    self.failure(
                        "vector",
                        "fetch_failed",
                        self.notes[-1] if self.notes else "Vector snapshot unavailable",
                    )
                state["vector_checked"] = time.time()
            if result and SHA.fullmatch(result[1]["version"]):
                state["vector"] = result[1]["version"]
            write_json(self.root / "toolchain.lock.json", state)
        self.selected["vector"] = result
        return result

    def opmodel(self, capability):
        if capability in self.selected:
            return self.selected[capability]
        if os.name == "nt":
            return None
        expected = PROFILES[capability]
        result = None
        with cache_lock(self.root):
            state = self.state()
            dest = self.root / "opmodel" / expected
            # Probe only this capability's managed installation and the selected runtime.
            result = self._local_model(dest, expected, capability)

            # Prefer a verified local interpreter even if this Python cannot install.
            if not result:
                try:
                    wheel_filename(expected)
                except ValueError as error:
                    self.failure(capability, "unsupported_platform", str(error))
                    self.selected[capability] = None
                    return None
            checked = state.setdefault("opmodel_checked", {})
            stale = time.time() - checked.get(capability, 0) > TTL
            if self.should_refresh(stale, result):
                result = self._refresh_model(state, result, dest, expected, capability)

                checked[capability] = time.time()
                write_json(self.root / "toolchain.lock.json", state)
        self.selected[capability] = result
        return result

    def should_refresh(self, stale, result):
        need = self.startup or not result
        return not self.offline and (self.refresh or (stale and need))

    def _compatibility(self, current, archive):
        with tempfile.TemporaryDirectory(dir=self.root) as tmp:
            candidate = Path(tmp)
            extract_estimation(archive, candidate)
            reason = vector_compatibility(current[0], candidate)
        return reason

    def _vector_revision(self, state):
        latest = None
        for api in (GITCODE_API, GITHUB_API):
            try:
                rows = metadata(api + "/commits?path=" + SUBDIR + "&per_page=5")
                latest = rows[0]["sha"]
                if not SHA.fullmatch(latest):
                    raise ValueError("invalid official commit")
                state["vector_notice"] = {
                    "version": latest,
                    "message": rows[0]["commit"]["message"].splitlines()[0][:240],
                }
                break
            except (OSError, ValueError, IndexError, KeyError) as error:
                self.notes.append(f"directory metadata: {message(error)}")
                latest = None
        return latest

    def _local_vector(self, state):
        result = None
        versions = [state.get("vector"), BASELINE]
        for version in dict.fromkeys(versions):
            if not version or not SHA.fullmatch(version):
                continue
            path = self.root / "estimation" / version
            try:
                identity = verified_snapshot(path)
                if self.startup:
                    vector_probe(path)
                result = path, identity
                break
            except (
                OSError,
                ValueError,
                KeyError,
                subprocess.SubprocessError,
            ) as error:
                if path.exists():
                    self.failure("vector", "probe_failed", message(error))
        return result

    def _local_model(self, dest, expected, capability):
        result = None
        for python in (dest / "venv/bin/python", Path(sys.executable)):
            try:
                if not python.is_file():
                    continue
                found = op_probe(python)
                if found["version"] == expected and found[capability]:
                    result = python, found
                    break
                self.failure(
                    capability,
                    "probe_failed",
                    f"Need {capability} in OpModel {expected}. "
                    f"Found {found['version']} with {capability}={found.get(capability)}.",
                )
            except (
                OSError,
                ValueError,
                KeyError,
                subprocess.SubprocessError,
            ) as error:
                why = message(error)
                if "No module named 'accel_model'" not in why:
                    self.failure(capability, "probe_failed", why)
        return result

    def _refresh_model(self, state, result, dest, expected, capability):
        stage = "fetch_failed"
        try:
            latest = metadata(PYPI + "/opmodel/json")["info"]["version"]
            state["pypi_latest_stable"] = latest
            if latest != PROFILES["physical"]:
                self.notes.append(
                    f"OpModel {latest}: unchanged capability profile pending interface review"
                )
            if not result:
                dest.parent.mkdir(parents=True, exist_ok=True)
                if dest.exists():
                    dest.rename(
                        dest.with_name(dest.name + f".damaged-{time.time_ns()}")
                    )
                with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
                    staging = Path(tmp) / "install"
                    staging.mkdir()
                    python = install_wheels(expected, staging)
                    stage = "probe_failed"
                    found = _check_installed_model(python, expected, capability)

                    staging.rename(dest)
                result = dest / "venv/bin/python", found
        except (
            OSError,
            ValueError,
            KeyError,
            StopIteration,
            subprocess.SubprocessError,
        ) as error:
            why = message(error) or "No matching release file"
            self.notes.append(f"OpModel {expected}: {why}")
            self.failure(capability, stage, self.notes[-1])
        return result

    def _publish_vector(self, revision, archive):
        path = self.root / "estimation" / revision
        if path.exists():
            try:
                identity = verified_snapshot(path)
            except (OSError, ValueError, KeyError):
                path.rename(path.with_name(path.name + f".damaged-{time.time_ns()}"))
            else:
                if self.startup:
                    vector_probe(path)
                return path, identity
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
            staging = Path(tmp) / "snapshot"
            extract_estimation(archive, staging)
            identity = vector_identity(staging, revision)
            vector_probe(staging)
            write_json(
                staging / "snapshot.json",
                {
                    "version": revision,
                    "sha256": {
                        name: file_hash(staging / name) for name in VECTOR_FILES
                    },
                },
            )
            staging.rename(path)
        return path, identity

    def _remote_vector(self, current, state):
        latest = self._vector_revision(state)

        if not latest and current:
            return current
        latest = latest or BASELINE
        if current and current[1]["version"] == latest:
            return current
        if state.get("vector_rejected", {}).get("version") == latest and current:
            self.notes.append(state["vector_rejected"]["reason"])
            return current
        if current or latest == BASELINE:
            candidate_version = latest
        else:
            candidate_version = BASELINE
            self.notes.append(
                f"directory {latest[:12]} has no verified predecessor; acquiring reviewed baseline"
            )
        for download in release_archives(self.root, candidate_version):
            try:
                archive = download()
                reason = self._compatibility(current, archive) if current else None

                if reason:
                    state["vector_rejected"] = {
                        "version": latest,
                        "reason": reason,
                    }
                    self.notes.append(reason)
                    return current
                return self._publish_vector(candidate_version, archive)
            except (
                OSError,
                ValueError,
                tarfile.TarError,
                subprocess.SubprocessError,
            ) as error:
                self.notes.append(f"archive {candidate_version[:12]}: {message(error)}")
        return current
