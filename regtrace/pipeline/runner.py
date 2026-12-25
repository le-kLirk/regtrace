"""Step 1: Runner.

Builds the environment image for a commit and runs pytest inside a Docker container
with no internet, as a non-admin user, with CPU, RAM and time limits.

How it works:
  env_image()  The student's requirements.txt is installed on top of the sandbox base image
                   (sandbox/Dockerfile.base). This is the only step with internet. The image name is a
                   hash of the requirements, so it is built once and reused by every commit with the
                   same requirements.
  run_tests()  The commit's files (from `git archive`) are copied into a new container, pytest runs
                   with the network switched off, and its JUnit XML report is read back and turned into
                   {test id: "passed" / "failed" / "error" / "skipped"}.

Tip: the worker itself runs inside Docker, so a folder path it sees (/app/data/repos/...) is not a
path on the host machine. That is why the files are copied in with put_archive() instead of mounted.

Try it by hand:  python -m regtrace.pipeline.runner <repo folder> <commit> [test id ...]
"""
import hashlib
import io
import re
import subprocess
import sys
import tarfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import docker
from docker.types import Mount
from requests.exceptions import ConnectionError as RequestsConnectionError
from requests.exceptions import ReadTimeout

from regtrace.config import settings
from regtrace.pipeline.types import RunResult

SANDBOX_DIR = Path(__file__).resolve().parents[2] / "sandbox"
REPORT = "/out/report.xml"          # pytest writes its report here, outside the student's folder
MAX_TRACEBACK_LINES = 60
LOAD_ERROR = "collection failure"   # pytest's message when a test file cannot even be imported


# --------------------------------------------------------------------------- Environment image

def short_hash(*parts: str) -> str:
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:12]


def image_exists(client, tag: str) -> bool:
    try:
        client.images.get(tag)
        return True
    except docker.errors.ImageNotFound:
        return False


def build_image(client, tag: str, files: dict[str, str]) -> None:
    """Builds an image from a Dockerfile and other files kept in memory. Raises docker.errors.BuildError."""
    client.images.build(fileobj=io.BytesIO(make_tar({k: v.encode("utf-8") for k, v in files.items()})),
                        custom_context=True, tag=tag, rm=True, forcerm=True)


def base_image(client) -> str:
    """The sandbox base image. Its name changes when sandbox/Dockerfile.base changes, so it is rebuilt."""
    dockerfile = (SANDBOX_DIR / "Dockerfile.base").read_text(encoding="utf-8")
    tag = f"regtrace-sandbox:{short_hash(dockerfile)}"
    if not image_exists(client, tag):
        build_image(client, tag, {"Dockerfile": dockerfile})
    return tag


def env_tag(base: str, requirements: str) -> str:
    return f"regtrace-env:{short_hash(base, requirements)}"


def env_image(client, requirements: str) -> str:
    """The image with the student's requirements installed. Raises docker.errors.BuildError."""
    base = base_image(client)
    tag = env_tag(base, requirements)
    if not image_exists(client, tag):
        dockerfile = (f"FROM {base}\n"
                      "USER root\n"
                      "COPY requirements.txt /tmp/requirements.txt\n"
                      "RUN pip install --no-cache-dir -r /tmp/requirements.txt\n"
                      "USER runner\n")
        build_image(client, tag, {"Dockerfile": dockerfile, "requirements.txt": requirements})
    return tag


def build_log(exc: docker.errors.BuildError) -> str:
    lines = [part.get("stream") or part.get("error") or "" for part in exc.build_log]
    text = re.sub(r"\x1b\[[0-9;]*m", "", "".join(lines))  # remove terminal colour codes
    return text[-3000:] or str(exc)


# --------------------------------------------------------------------------- Run the tests

def git_output(repo_path: str, *args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=repo_path, capture_output=True, check=True).stdout


def read_requirements(repo_path: str, sha: str) -> str:
    try:
        return git_output(repo_path, "show", f"{sha}:requirements.txt").decode("utf-8")
    except subprocess.CalledProcessError:
        return ""  # no requirements.txt in this commit


def make_tar(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def pytest_command(test_ids: list[str] | None) -> list[str]:
    # --continue-on-collection-errors: one test file that cannot be imported (for example a syntax error in
    # the code it uses) must not stop pytest from running the other test files.
    return ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider", "--continue-on-collection-errors",
            "-o", "junit_family=xunit1", f"--junitxml={REPORT}", *(test_ids or [])]


def sandbox_options() -> dict:
    """The safety settings for every test container (offline, non-admin, limited)."""
    return dict(
        network_mode="none",                      # no internet and no local network
        user="1000:1000",                         # the non-admin "runner" user from Dockerfile.base
        read_only=True,                           # the system files cannot be changed
        tmpfs={"/tmp": "rw,size=64m"},
        mounts=[Mount("/work", None, type="volume"), Mount("/out", None, type="volume")],
        environment={"PYTHONDONTWRITEBYTECODE": "1", "HOME": "/tmp", "PYTHONPATH": "/work"},
        nano_cpus=int(settings.container_cpu * 1_000_000_000),
        mem_limit=settings.container_mem,
        memswap_limit=settings.container_mem,     # no extra swap memory
        pids_limit=256,                           # stops a fork bomb
        cap_drop=["ALL"],
        security_opt=["no-new-privileges"],
    )


def read_file(container, path: str) -> str | None:
    try:
        stream, _ = container.get_archive(path)
    except docker.errors.NotFound:
        return None
    with tarfile.open(fileobj=io.BytesIO(b"".join(stream))) as tar:
        return tar.extractfile(tar.getmembers()[0]).read().decode("utf-8")


def test_id_of(case: ET.Element) -> str:
    """Turns a JUnit <testcase> into a pytest test id, e.g. tests/test_fines.py::test_fine_one_day_late."""
    file, classname, name = case.get("file"), case.get("classname", ""), case.get("name", "")
    if not file:
        return name  # a file that could not even be imported
    module = file[:-3].replace("/", ".")
    inside = classname[len(module) + 1:] if classname.startswith(module + ".") else ""
    return "::".join([file, *(inside.split(".") if inside else []), name])


def parse_report(xml_text: str) -> tuple[dict[str, str], dict[str, dict]]:
    """Reads pytest's JUnit XML. Returns (results, details of each failed test)."""
    results, details = {}, {}
    for case in ET.fromstring(xml_text).iter("testcase"):
        test_id = test_id_of(case)
        outcome = "passed"
        for tag, name in (("failure", "failed"), ("error", "error"), ("skipped", "skipped")):
            problem = case.find(tag)
            if problem is not None:
                outcome = name
                if name != "skipped":
                    lines = (problem.text or "").splitlines()
                    details[test_id] = {"message": problem.get("message", ""),
                                        "traceback": lines[-MAX_TRACEBACK_LINES:]}
                break
        results[test_id] = outcome
    return results, details


def load_error_message(detail: dict) -> str:
    """The reason a test file could not be imported: the last "E   ..." line of pytest's traceback."""
    for line in reversed(detail.get("traceback") or []):
        if line.startswith("E "):
            return "Test file could not be imported: " + line[1:].strip()
    return "Test file could not be imported"


def spread_load_errors(result: RunResult, test_ids) -> RunResult:
    """A test file that cannot be imported gives pytest one error for the whole file
    (e.g. "tests/test_fines.py::tests.test_fines") and no result for the tests inside it.
    Each test in `test_ids` from such a file gets "error" with that file's details, so it counts as
    failing instead of missing. Found in testing: a missing "]" in library/fines.py opened no case.
    """
    broken = {test_id.split("::")[0]: test_id for test_id, outcome in result.results.items()
              if outcome == "error" and result.details.get(test_id, {}).get("message") == LOAD_ERROR}
    for test_id in test_ids:
        file_error = broken.get(test_id.split("::")[0])
        if file_error and test_id not in result.results:
            result.results[test_id] = "error"
            detail = result.details[file_error]
            result.details[test_id] = {**detail, "message": load_error_message(detail)}
    return result


def run_tests(repo_path: str, sha: str, test_ids: list[str] | None = None, mode: str = "full") -> RunResult:
    """Run the tests of the repository at `repo_path` on commit `sha`.

    test_ids=None runs the whole suite. A list runs only those tests (used by triage, bisect,
    the verifier and the fix tracker). Never raises for a student code problem: an install
    failure returns status="build_error", a time-out returns status="timeout".
    `mode` is only saved by the worker; every mode runs the same way.
    If a test file cannot be imported, each asked-for test in it gets "error" (see spread_load_errors).
    """
    started = time.monotonic()
    client = docker.from_env()
    files = git_output(repo_path, "archive", "--format=tar", sha)
    try:
        image = env_image(client, read_requirements(repo_path, sha))
    except docker.errors.BuildError as exc:
        return RunResult(status="build_error", duration=time.monotonic() - started,
                         details={"build": {"message": build_log(exc), "traceback": []}})

    container = client.containers.create(image, pytest_command(test_ids), **sandbox_options())
    try:
        container.put_archive("/work", files)
        container.start()
        try:
            container.wait(timeout=settings.test_timeout)
        except (ReadTimeout, RequestsConnectionError):
            container.kill()
            return RunResult(status="timeout", env_image=image, duration=time.monotonic() - started)
        report = read_file(container, REPORT)
        if report is None:  # pytest could not start at all, for example the memory limit was hit
            log = container.logs().decode("utf-8", errors="replace")[-3000:]
            return RunResult(status="build_error", env_image=image, duration=time.monotonic() - started,
                             details={"pytest": {"message": log, "traceback": []}})
        results, details = parse_report(report)
        result = RunResult(status="ok", results=results, env_image=image,
                           duration=time.monotonic() - started, details=details)
        return spread_load_errors(result, test_ids or [])
    finally:
        container.remove(v=True, force=True)


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit("Usage: python -m regtrace.pipeline.runner <repo folder> <commit> [test id ...]")
    result = run_tests(sys.argv[1], sys.argv[2], sys.argv[3:] or None)
    print(f"status {result.status}, {len(result.passed())} passed, {len(result.failed())} failed, "
          f"{result.duration:.1f} s, image {result.env_image}")
    for test_id in sorted(result.failed()):
        print(f"  FAILED {test_id}: {result.details.get(test_id, {}).get('message', '')}")
    for name, detail in result.details.items():
        if name in ("build", "pytest"):
            print(detail["message"])
