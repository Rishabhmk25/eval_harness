"""Collect coding submissions and verify offline pytest results against trusted controls."""

from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from harness.sandbox import FILE_LIMIT, REPORT_LIMIT, CommandResult, ContainerSandbox, DockerError
from harness.tasks import validate_output_files, validate_relative_posix_path
from harness.types import Grade, Submission, Task

TOTAL_LIMIT = 5 * FILE_LIMIT
MAX_REPORT_BYTES = REPORT_LIMIT
DEFAULT_GRADE_TIMEOUT_S = 30.0
GRADER_PYTEST_CONFIG = "/opt/grader/pytest.ini"
GRADER_REPORT_PATH = "/reports/grade.xml"


class InvalidSubmission(ValueError):
    """A declared output failed validation before grading."""


def collect_submission(
    task: Task,
    agent: ContainerSandbox,
    *,
    final_answer: str | None = None,
    tool_events: tuple[dict[str, Any], ...] = (),
) -> Submission:
    """Consume the agent container. Each helper call returns one raw file, never an archive."""
    files: dict[str, str] = {}
    total = 0
    with agent.collecting():
        paths = validate_output_files(list(task.output_files))
        for path in paths:
            try:
                data = agent.read_bytes(path)
            except DockerError as error:
                # The isolated helper reserves 65 for invalid workspace entries.
                if error.returncode == 65:
                    raise InvalidSubmission(f"Invalid or missing output {path!r}") from error
                raise
            total += len(data)
            if len(data) > FILE_LIMIT or total > TOTAL_LIMIT:
                raise InvalidSubmission(f"Submission exceeds byte limit at {path!r}")
            try:
                files[path] = data.decode("utf-8")
            except UnicodeDecodeError as error:
                raise InvalidSubmission(f"Invalid UTF-8 in {path!r}") from error
    return Submission(files=files, final_answer=final_answer, tool_events=tool_events)


def _read_regular_tree(root: Path, *, dest_prefix: str = "") -> dict[str, bytes]:
    """Read regular files from a trusted task subdirectory without following symlinks."""
    if not root.exists():
        return {}
    if root.is_symlink() or not root.is_dir():
        raise ValueError(f"Expected regular directory (not symlink): {root}")
    files: dict[str, bytes] = {}
    for path in sorted(root.rglob("*"), key=lambda p: p.relative_to(root).as_posix()):
        if path.is_symlink():
            raise ValueError(f"Symlink forbidden in trusted directory: {path}")
        if path.is_dir():
            continue
        if not path.is_file():
            raise ValueError(f"Special file forbidden in trusted directory: {path}")
        rel = validate_relative_posix_path(path.relative_to(root).as_posix())
        dest = f"{dest_prefix}{rel}" if dest_prefix else rel
        files[dest] = path.read_bytes()
    return files


def assemble_grader(
    task: Task,
    task_dir: Path,
    submission: Submission,
    grader: ContainerSandbox,
) -> None:
    """Stage starter, validated submission outputs, and hidden tests into a fresh grader."""
    if grader.config.labels.role != "grader":
        raise ValueError(f"Expected grader role sandbox, got {grader.config.labels.role!r}")

    declared = validate_output_files(list(task.output_files))
    declared_set = set(declared)
    extra = sorted(set(submission.files) - declared_set)
    if extra:
        raise InvalidSubmission(f"Undeclared submission files rejected before grading: {extra}")

    overlay: dict[str, bytes] = {}
    total = 0
    for path in declared:
        if path not in submission.files:
            raise InvalidSubmission(f"Missing declared submission output {path!r}")
        encoded = submission.files[path].encode("utf-8")
        total += len(encoded)
        if len(encoded) > FILE_LIMIT or total > TOTAL_LIMIT:
            raise InvalidSubmission(f"Submission exceeds byte limit at {path!r}")
        overlay[path] = encoded

    starter_files = _read_regular_tree(task_dir / "starter")
    hidden_files = _read_regular_tree(task_dir / "hidden", dest_prefix="hidden/")
    if not hidden_files:
        raise ValueError(f"Task has no hidden test files under {task_dir / 'hidden'}")

    # Stage in trusted order: starter -> validated submission -> hidden tests.
    grader.stage_files(starter_files)
    if overlay:
        grader.stage_files(overlay)
    grader.stage_files(hidden_files)


def build_grader_command(*, report_path: str = GRADER_REPORT_PATH) -> list[str]:
    """Build the section 2.3 pytest invocation command for the offline grader."""
    return [
        "env",
        "-u",
        "PYTHONPATH",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1",
        "python",
        "-m",
        "pytest",
        "-q",
        "-p",
        "no:cacheprovider",
        "-c",
        GRADER_PYTEST_CONFIG,
        "--rootdir=/workspace",
        "--confcutdir=/workspace/hidden",
        f"--junitxml={report_path}",
        "/workspace/hidden/",
    ]


def invoke_grader(
    grader: ContainerSandbox,
    *,
    timeout_s: float = DEFAULT_GRADE_TIMEOUT_S,
    report_path: str = GRADER_REPORT_PATH,
) -> CommandResult:
    """Invoke pytest in the grader workspace with a clean environment and deadline."""
    cmd = build_grader_command(report_path=report_path)
    return grader.run(cmd, timeout_s=timeout_s)


class BrokenGrader(RuntimeError):
    """The trusted control failed. Block the pack before scoring submissions."""


def verify_report(task: Task, result: CommandResult, report: bytes) -> Grade:
    """Check pytest evidence for reviewed tasks. Shared-process code can forge XML and exits."""
    expected = task.expected_tests
    if not expected or any(not name for name in expected):
        raise BrokenGrader("Missing frozen test inventory")
    evidence: dict[str, Any] = {"exit_code": result.exit_code, "timed_out": result.timed_out}
    if result.timed_out:
        return Grade(False, "submission_timeout", evidence)
    if result.exit_code >= 128:
        return Grade(None, "unknown_termination", evidence)
    if result.exit_code in (3, 4, 126, 127):
        return Grade(None, "grader_error", evidence)
    if not report or len(report) > MAX_REPORT_BYTES:
        return Grade(False, "invalid_report", evidence)
    try:
        xml = report.decode("utf-8")
        if "<!DOCTYPE" in xml or "\x00" in xml:
            raise ValueError("Unsupported XML")
        root = ET.fromstring(xml)
        if root.tag != "testsuites" or len(root) != 1 or root[0].tag != "testsuite":
            raise ValueError("Expected one pytest suite")
        suite = root[0]
        if any((node.text or "").strip() for node in (root, suite)):
            raise ValueError("Unexpected suite content")
        ids = []
        counts = {"tests": len(suite), "failures": 0, "errors": 0, "skipped": 0}
        for case in suite:
            if case.tag != "testcase" or not case.get("classname") or not case.get("name"):
                raise ValueError("Invalid test case")
            ids.append(case.attrib["classname"] + "::" + case.attrib["name"])
            if (case.text or "").strip() or (case.tail or "").strip():
                raise ValueError("Unexpected case content")
            if len(case) > 1:
                raise ValueError("Conflicting test outcomes")
            if len(case):
                if len(case[0]) or (case[0].tail or "").strip():
                    raise ValueError("Unexpected nested result")
                outcome = {"failure": "failures", "error": "errors", "skipped": "skipped"}[
                    case[0].tag
                ]
                counts[outcome] += 1
        if any(suite.get(key) != str(value) for key, value in counts.items()):
            raise ValueError("Inconsistent suite counters")
    except (ET.ParseError, ValueError, KeyError, LookupError):
        return Grade(False, "invalid_report", evidence)

    evidence.update(counts)
    evidence["inventory_matches"] = Counter(ids) == Counter(expected)
    if not evidence["inventory_matches"]:
        return Grade(False, "inventory_mismatch", evidence)
    if result.exit_code or counts["errors"] or counts["failures"] or counts["skipped"]:
        return Grade(False, "tests_failed", evidence)
    return Grade(True, "passed", evidence)


def verify_grader(task: Task, grader: ContainerSandbox, result: CommandResult) -> Grade:
    """Read the report while its tmpfs is still mounted."""
    if result.timed_out:
        return verify_report(task, result, b"")
    try:
        report = grader.read_grade_report()
    except DockerError as error:
        if error.returncode != 65:
            raise
        report = b""
    return verify_report(task, result, report)


class CodingScorer:
    """Check a trusted reference once per frozen task in this scoring session."""

    def __init__(
        self,
        task_dir: Path,
        grader_factory: Callable[[], ContainerSandbox],
        *,
        timeout_s: float = DEFAULT_GRADE_TIMEOUT_S,
    ) -> None:
        self.task_dir = task_dir
        self.grader_factory = grader_factory
        self.timeout_s = timeout_s
        self._verified: Task | None = None

    def _grade(self, task: Task, submission: Submission) -> Grade:
        with self.grader_factory() as grader:
            assemble_grader(task, self.task_dir, submission, grader)
            result = invoke_grader(grader, timeout_s=self.timeout_s)
            return verify_grader(task, grader, result)

    def check_reference(self, task: Task) -> None:
        self._verified = None
        try:
            files = _read_regular_tree(self.task_dir / "solution")
            declared = set(task.output_files)
            reference = Submission(
                {path: data.decode("utf-8") for path, data in files.items() if path in declared}
            )
            control = self._grade(task, reference)
        except (ValueError, OSError) as error:
            raise BrokenGrader(f"Invalid reference for {task.task_key}") from error
        if control.correctness is not True:
            raise BrokenGrader(f"Reference failed for {task.task_key}: {control.reason}")
        self._verified = task

    def score(self, task: Task, submission: Submission) -> Grade:
        if self._verified != task:
            self.check_reference(task)
        try:
            return self._grade(task, submission)
        except InvalidSubmission:
            return Grade(False, "invalid_submission")
