"""Regression cases for premature exits and inconsistent pytest evidence."""

from dataclasses import replace
from pathlib import Path

import pytest

from harness.sandbox import CommandResult
from harness.scorers.coding import MAX_REPORT_BYTES, BrokenGrader, verify_report
from harness.tasks import load_task

TASK = replace(load_task(Path("tasks/practice/is_palindrome")), expected_tests=("m::a", "m::b"))
OK = CommandResult(0, "", "")
XML = (
    b'<testsuites><testsuite tests="2" failures="0" errors="0" skipped="0">'
    b'<testcase classname="m" name="b"/><testcase classname="m" name="a"/>'
    b"</testsuite></testsuites>"
)


@pytest.mark.parametrize(
    "report",
    [
        b"",
        b" ",
        XML[:-1],
        XML + XML,
        XML.replace(b'tests="2"', b'tests="1"'),
        XML.replace(b'name="a"', b'name="b"'),
        XML.replace(b'name="a"', b'name="extra"'),
        XML.replace(b'errors="0"', b'errors="1"'),
        XML.replace(b'failures="0"', b'failures="1"'),
        XML.replace(b'skipped="0"', b'skipped="1"'),
        XML.replace(b"/>", b"><skipped/></testcase>"),
        XML.replace(b"/>", b"><failure/></testcase>"),
        XML.replace(b"/>", b"><error/></testcase>"),
        XML.replace(b"/>", b"><failure/><error/></testcase>"),
        XML.replace(b"/>", b"><failure><error/></failure></testcase>"),
        XML.replace(b"</testsuite>", b"garbage</testsuite>"),
        b"<!DOCTYPE testsuites>" + XML,
        XML.ljust(MAX_REPORT_BYTES + 1),
    ],
)
def test_zero_exit_cannot_rescue_invalid_report(report: bytes) -> None:
    assert verify_report(TASK, OK, report).correctness is False


@pytest.mark.parametrize("outcome", ["failure", "error", "skipped"])
def test_consistent_negative_cases(outcome: str) -> None:
    counter = "skipped" if outcome == "skipped" else outcome + "s"
    report = XML.replace(f'{counter}="0"'.encode(), f'{counter}="2"'.encode())
    report = report.replace(b"/>", f"><{outcome}/></testcase>".encode())
    assert verify_report(TASK, OK, report).reason == "tests_failed"


def test_inventory_multiplicity_and_exit_status() -> None:
    assert verify_report(TASK, OK, XML).correctness
    assert not verify_report(TASK, replace(OK, exit_code=1), XML).correctness
    assert verify_report(TASK, replace(OK, exit_code=137), XML).correctness is None
    assert verify_report(TASK, replace(OK, timed_out=True), XML).reason == "submission_timeout"
    repeated = replace(TASK, expected_tests=("m::b", "m::b"))
    assert verify_report(repeated, OK, XML.replace(b'name="a"', b'name="b"')).correctness
    with pytest.raises(BrokenGrader):
        verify_report(replace(TASK, expected_tests=()), OK, XML)
