"""Runner.

The first tests need no Docker. The others really start containers: they are skipped when Docker is not
running, and the first time they also download python:3.11-slim and pytest (needs internet, about 30 s).
"""
import json
import os
import subprocess

import docker
import pytest

from planted import build
from regtrace.config import settings
from regtrace.pipeline import runner
from regtrace.pipeline.types import RunResult

REPORT = """<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite name="pytest">
<testcase classname="tests.test_fines" name="test_no_fine_on_time" file="tests/test_fines.py" line="3" />
<testcase classname="tests.test_fines" name="test_fine_one_day_late" file="tests/test_fines.py" line="7">
<failure message="assert 0.0 == 0.5">def test_fine_one_day_late():
&gt;       assert calculate_fine(1) == 0.5
E       assert 0.0 == 0.5

tests/test_fines.py:8: AssertionError</failure></testcase>
<testcase classname="tests.sub.test_x.TestLoans" name="test_a[1-2]" file="tests/sub/test_x.py" line="9" />
<testcase classname="tests.test_y" name="test_skip" file="tests/test_y.py" line="1"><skipped message="later" /></testcase>
<testcase classname="" name="tests.test_broken"><error message="collection failure">ImportError: no module</error></testcase>
</testsuite></testsuites>"""


def test_parse_report_gives_pytest_test_ids():
    results, details = runner.parse_report(REPORT)
    assert results == {
        "tests/test_fines.py::test_no_fine_on_time": "passed",
        "tests/test_fines.py::test_fine_one_day_late": "failed",
        "tests/sub/test_x.py::TestLoans::test_a[1-2]": "passed",
        "tests/test_y.py::test_skip": "skipped",
        "tests.test_broken": "error",
    }
    failure = details["tests/test_fines.py::test_fine_one_day_late"]
    assert failure["message"] == "assert 0.0 == 0.5"
    assert failure["traceback"][-1] == "tests/test_fines.py:8: AssertionError"
    assert set(details) == {"tests/test_fines.py::test_fine_one_day_late", "tests.test_broken"}


def test_env_image_name_depends_only_on_requirements():
    base = "regtrace-sandbox:abc"
    assert runner.env_tag(base, "pytest>=8\n") == runner.env_tag(base, "pytest>=8\n")
    assert runner.env_tag(base, "pytest>=8\n") != runner.env_tag(base, "pytest>=8\nrequests\n")


def test_sandbox_is_offline_and_limited():
    options = runner.sandbox_options()
    assert options["network_mode"] == "none" and options["user"] == "1000:1000" and options["read_only"]
    assert options["mem_limit"] == settings.container_mem and options["cap_drop"] == ["ALL"]


# --------------------------------------------------------------------------- with Docker

FILE_ERROR = "tests/test_fines.py::tests.test_fines"  # what pytest gives for a test file that cannot be imported


def load_error_result() -> RunResult:
    return RunResult(status="ok", results={FILE_ERROR: "error", "tests/test_books.py::test_title": "passed"},
                     details={FILE_ERROR: {"message": "collection failure",
                                           "traceback": ["E   SyntaxError: '[' was never closed"]}})


def test_pytest_keeps_going_when_a_test_file_cannot_be_imported():
    assert "--continue-on-collection-errors" in runner.pytest_command(None)
    assert runner.pytest_command(["tests/test_a.py::test_x"])[-1] == "tests/test_a.py::test_x"


def test_tests_in_a_file_that_cannot_be_imported_count_as_errors():
    known = ["tests/test_fines.py::test_fine_one_day_late", "tests/test_fines.py::TestStudent::test_discount",
             "tests/test_books.py::test_title", "tests/test_gone.py::test_old"]
    result = runner.spread_load_errors(load_error_result(), known)
    assert result.results["tests/test_fines.py::test_fine_one_day_late"] == "error"
    assert result.results["tests/test_fines.py::TestStudent::test_discount"] == "error"
    detail = result.details["tests/test_fines.py::test_fine_one_day_late"]
    assert detail["message"] == "Test file could not be imported: SyntaxError: '[' was never closed"
    assert detail["traceback"] == ["E   SyntaxError: '[' was never closed"]
    assert result.details[FILE_ERROR]["message"] == "collection failure"  # the file's own entry is unchanged
    assert result.results["tests/test_books.py::test_title"] == "passed"  # its own result is kept
    assert "tests/test_gone.py::test_old" not in result.results           # still missing, as before


def test_an_ordinary_error_is_not_spread():
    result = RunResult(status="ok", results={"tests/test_a.py::test_x": "error"},
                       details={"tests/test_a.py::test_x": {"message": "fixture 'db' not found"}})
    runner.spread_load_errors(result, ["tests/test_a.py::test_y"])
    assert "tests/test_a.py::test_y" not in result.results


def docker_running() -> bool:
    try:
        return docker.from_env().ping()
    except Exception:
        return False


needs_docker = pytest.mark.skipif(not docker_running(), reason="Docker is not running")


def make_repo(folder, files: dict[str, str]) -> str:
    """A small git repository with one commit. Returns the commit SHA."""
    folder.mkdir()
    for name, text in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text, encoding="utf-8")
    env = {**os.environ, "GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@example.com"}
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "test"]):
        subprocess.run(["git", *args], cwd=folder, env=env, check=True)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=folder, capture_output=True, text=True).stdout.strip()


@pytest.fixture(scope="module")
def library_app(tmp_path_factory):
    out = tmp_path_factory.mktemp("runner") / "library-app"
    build.build(out)
    return str(out), json.loads(build.ANSWERS.read_text(encoding="utf-8"))


@needs_docker
def test_planted_bug_passes_on_good_and_fails_on_guilty_commit(library_app):
    repo, answers = library_app
    p01 = answers[0]
    good = runner.run_tests(repo, p01["good"], [p01["test_id"]])
    assert good.status == "ok" and good.passed() == {p01["test_id"]}
    bad = runner.run_tests(repo, p01["culprit"])  # whole suite
    assert bad.status == "ok" and bad.failed() == {p01["test_id"]} and len(bad.passed()) > 20
    message = bad.details[p01["test_id"]]["message"]
    assert message.startswith("assert 0.0 == 0.5") and "calculate_fine(1)" in message
    assert bad.env_image.startswith("regtrace-env:")


@needs_docker
def test_broken_requirements_give_build_error(library_app):
    repo, answers = library_app
    broken = answers[3]["skip"][0]  # P04: "reqeusts" typo in requirements.txt
    result = runner.run_tests(repo, broken)
    assert result.status == "build_error" and "reqeusts" in result.details["build"]["message"]


@needs_docker
def test_tests_run_offline_as_non_admin_on_read_only_files(tmp_path):
    sha = make_repo(tmp_path / "student", {"tests/test_sandbox.py": '''import os, socket, pytest

def test_no_internet():
    with pytest.raises(OSError):
        socket.create_connection(("1.1.1.1", 53), timeout=3)

def test_not_admin():
    assert os.getuid() == 1000

def test_cannot_change_system_files():
    with pytest.raises(OSError):
        open("/etc/passwd", "a")
'''})
    result = runner.run_tests(str(tmp_path / "student"), sha)
    assert result.status == "ok"
    assert result.results == {f"tests/test_sandbox.py::{name}": "passed"
                              for name in ("test_no_internet", "test_not_admin", "test_cannot_change_system_files")}


@needs_docker
def test_syntax_error_in_the_code_fails_its_tests_and_the_rest_still_run(tmp_path):
    sha = make_repo(tmp_path / "student", {
        "lib/__init__.py": "",
        "lib/fines.py": "def fine(days):\n    rate = [0.5\n    return days * rate\n",  # "]" is missing
        "tests/test_fines.py": "from lib.fines import fine\n\ndef test_fine():\n    assert fine(1) == 0.5\n",
        "tests/test_books.py": "def test_title():\n    assert True\n",
    })
    whole = runner.run_tests(str(tmp_path / "student"), sha)
    assert whole.status == "ok" and whole.results["tests/test_books.py::test_title"] == "passed"
    assert whole.results["tests/test_fines.py::tests.test_fines"] == "error"
    asked = runner.run_tests(str(tmp_path / "student"), sha, ["tests/test_fines.py::test_fine"])
    assert asked.status == "ok" and asked.results["tests/test_fines.py::test_fine"] == "error"
    assert "SyntaxError" in "\n".join(asked.details["tests/test_fines.py::test_fine"]["traceback"])


@needs_docker
def test_endless_test_gives_timeout(tmp_path, monkeypatch):
    sha = make_repo(tmp_path / "student", {"tests/test_slow.py": "import time\n\ndef test_slow():\n    time.sleep(60)\n"})
    monkeypatch.setattr(settings, "test_timeout", 3)
    result = runner.run_tests(str(tmp_path / "student"), sha)
    assert result.status == "timeout"
