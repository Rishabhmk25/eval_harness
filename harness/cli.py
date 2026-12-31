"""Command-line entry point for the Agent Eval Harness (T0.1.1, T2.6)."""

from __future__ import annotations

import argparse
import json
import time
import uuid
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path

from harness import __version__
from harness.analysis.diff import compare
from harness.analysis.report import render_json, render_markdown, write_report
from harness.analysis.statistics import load_arm
from harness.artifacts import ReplayError
from harness.experiment import _config_hash, replay_attempt, run_plan
from harness.llm import LLMError, ProviderConfig, load_provider_config, resolve_provider_api_key
from harness.planner import (
    ExperimentManifest,
    PlanError,
    format_plan_summary,
    plan_experiment,
    restore_plan,
)
from harness.proxy.accounting import gateway_account
from harness.recovery import component, run_lock
from harness.runner import AttemptIdentity
from harness.types import RunPolicy


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="harness",
        description="Single-operator evaluation harness for coding agents.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    sub = parser.add_subparsers(dest="command")

    export = sub.add_parser("export", help="Build a sanitized B1 bundle for review.")
    export.add_argument("run_id")
    export.add_argument("--runs-dir", type=Path, default=Path("runs"))
    export.add_argument(
        "--publish-reviewed",
        action="store_true",
        help="Publish the matching four files after manual review.",
    )

    p_plan = sub.add_parser("plan", help="Resolve an experiment YAML and print cost estimates.")
    p_plan.add_argument("experiment", type=Path)
    p_plan.add_argument("--concurrency", type=int, default=None)
    p_plan.add_argument("--tasks-root", type=Path, default=Path("tasks"))

    p_run = sub.add_parser("run", help="Execute a frozen experiment plan.")
    p_run.add_argument("experiment", type=Path)
    p_run.add_argument("--concurrency", type=int, default=None)
    p_run.add_argument("--run-id", default=None)
    p_run.add_argument("--runs-dir", type=Path, default=Path("runs"))
    p_run.add_argument("--tasks-root", type=Path, default=Path("tasks"))

    p_resume = sub.add_parser("resume", help="Resume an interrupted run from its frozen manifest.")
    p_resume.add_argument("run_id")
    p_resume.add_argument("--runs-dir", type=Path, default=Path("runs"))
    p_resume.add_argument("--tasks-root", type=Path, default=Path("tasks"))

    p_replay = sub.add_parser("replay", help="Replay recorded attempts offline.")
    p_replay.add_argument("run_id")
    p_replay.add_argument("--offline", action="store_true", help="Disable upstream access.")
    p_replay.add_argument(
        "--use-local-images",
        action="store_true",
        help="Compare with local builds and record the changed image IDs.",
    )
    p_replay.add_argument("--runs-dir", type=Path, default=Path("runs"))
    p_replay.add_argument("--tasks-root", type=Path, default=Path("tasks"))
    p_replay.add_argument("--derived-run-id", default=None)
    p_replay.add_argument("--arm", default=None)
    p_replay.add_argument("--task", default=None)
    p_replay.add_argument("--repeat", type=int, default=0)
    p_replay.add_argument("--attempt", type=int, default=1)

    p_report = sub.add_parser("report", help="Rebuild report.md and summary.json from artifacts.")
    p_report.add_argument("run_id")
    p_report.add_argument("--runs-dir", type=Path, default=Path("runs"))
    p_report.add_argument("--json", action="store_true")

    p_diff = sub.add_parser("diff", help="Compare two arms (<run_id>/<arm_id>).")
    p_diff.add_argument("arm_a")
    p_diff.add_argument("arm_b")
    p_diff.add_argument("--runs-dir", type=Path, default=Path("runs"))
    p_diff.add_argument("--json", action="store_true")

    p_val = sub.add_parser("validate-pack", help="Validate and freeze a coding task pack.")
    p_val.add_argument("pack", type=Path)
    p_val.add_argument("--write-inventory", action="store_true")

    p_doc = sub.add_parser("doctor", help="Inspect host isolation, images, and headroom.")
    p_doc.add_argument("--live", action="store_true", help="Run a capped live provider probe.")
    p_doc.add_argument("--experiment", type=Path, default=None)
    p_doc.add_argument("--max-requests", type=int, default=2)
    p_doc.add_argument("--runs-dir", type=Path, default=Path("runs"))
    p_doc.add_argument("--json", action="store_true")

    for command in (p_run, p_resume, p_doc):
        command.add_argument("--providers-config", type=Path, default=Path("config/providers.yaml"))
    return parser


def _parse_arm_selector(selector: str) -> tuple[str, str]:
    if selector.count("/") != 1:
        raise ValueError(f"Expected <run_id>/<arm_id>, got {selector!r}")
    run_id, arm_id = selector.split("/", 1)
    if not run_id or not arm_id:
        raise ValueError(f"Invalid selector {selector!r}")
    return run_id, arm_id


def _provider(plan: ExperimentManifest, path: Path) -> ProviderConfig | None:
    if plan.mode != "live":
        return None
    arm = plan.arms[0]
    if any((a.provider, a.model) != (arm.provider, arm.model) for a in plan.arms):
        raise ValueError("A single provider and model are required")
    return load_provider_config(path, arm.provider, model=arm.model)


def _probe(args: argparse.Namespace) -> dict[str, object]:
    from harness.doctor import PROBE_MAX_REQUESTS, PROBE_MAX_TOKENS, run_live_probe

    if not args.experiment or not 1 <= args.max_requests <= PROBE_MAX_REQUESTS:
        raise ValueError("Specify a live --experiment and one or two requests")
    plan = plan_experiment(args.experiment)
    provider = _provider(plan, args.providers_config)
    if not provider:
        raise ValueError("Probe requires a live plan")
    resolve_provider_api_key(provider)
    arm = plan.arms[0]
    policy = RunPolicy(plan.split, 1, args.max_requests, args.max_requests, PROBE_MAX_TOKENS, 1)
    directory = args.runs_dir / f"probe-{uuid.uuid4().hex[:12]}"
    with (
        run_lock(directory, resume=False),
        gateway_account(
            directory,
            policy,
            provider,
            account_alias=provider.name,
            model=arm.model,
            max_output_tokens=256,
        ) as owner,
    ):
        client = owner.client(arm.sampling, deadline_monotonic=time.monotonic() + 90)
        result = run_live_probe(
            client, requested_model=arm.model, live=True, max_requests=args.max_requests
        )
        return {
            **asdict(result),
            "requests_sent": len(owner.journal.settled) + len(owner.journal.holds),
            "unresolved_holds": len(owner.journal.holds),
        }


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0

    try:
        if args.command == "export":
            from harness.export import export_run

            try:
                print(
                    export_run(args.run_id, runs_dir=args.runs_dir, publish=args.publish_reviewed)
                )
            except Exception:
                # Input exceptions can contain private paths, arbitrary keys and provider text.
                print("Export refused. Check the frozen plan, run records and review destination.")
                return 1
            return 0

        if args.command == "plan":
            manifest = plan_experiment(
                args.experiment,
                tasks_root=args.tasks_root,
                concurrency_override=args.concurrency,
            )
            print(format_plan_summary(manifest))
            return 0

        if args.command == "run":
            manifest = plan_experiment(
                args.experiment,
                tasks_root=args.tasks_root,
                concurrency_override=args.concurrency,
            )
            run_id = args.run_id or f"{manifest.name}-{uuid.uuid4().hex[:8]}"
            provider = _provider(manifest, args.providers_config)
            result = run_plan(
                manifest,
                provider=provider,
                account_alias=provider.name if provider else None,
                max_output_tokens=manifest.metadata.get("max_output_tokens"),
                runs_dir=args.runs_dir,
                run_id=run_id,
                tasks_root=args.tasks_root,
            )
            print(
                f"run_id={run_id} completed={len(result.completed)} pending={len(result.pending)}"
            )
            if result.pending or result.worker_errors or result.stop_reason:
                print(
                    "Stopped",
                    result.stop_reason or "unfinished work",
                    [type(e).__name__ for _, e in result.worker_errors],
                )
                return 1
            return 0

        if args.command == "resume":
            run_dir = args.runs_dir / component(args.run_id)
            manifest_path = run_dir / "manifest.json"
            if not manifest_path.is_file():
                print(f"Error: manifest not found for run {args.run_id!r}")
                return 1
            saved = json.loads(manifest_path.read_text())
            if saved["run_id"] != args.run_id or _config_hash(saved) != saved["config_hash"]:
                raise ValueError("Changed configuration or run identity")
            manifest = restore_plan(saved, args.tasks_root)
            provider = _provider(manifest, args.providers_config)
            result = run_plan(
                manifest,
                provider=provider,
                account_alias=provider.name if provider else None,
                max_output_tokens=manifest.metadata.get("max_output_tokens"),
                runs_dir=args.runs_dir,
                run_id=args.run_id,
                tasks_root=args.tasks_root,
                resume=True,
            )
            print(
                f"run_id={args.run_id} resumed_completed={len(result.completed)} "
                f"pending={len(result.pending)}"
            )
            if result.pending or result.worker_errors or result.stop_reason:
                print(
                    "Stopped",
                    result.stop_reason or "unfinished work",
                    [type(e).__name__ for _, e in result.worker_errors],
                )
                return 1
            return 0

        if args.command == "replay":
            if not args.offline:
                print("Error: replay requires --offline (live fallback is disabled)")
                return 2
            source_dir = args.runs_dir / args.run_id
            manifest_path = source_dir / "manifest.json"
            if not manifest_path.is_file():
                print(f"Error: manifest not found for run {args.run_id!r}")
                return 1
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            arm_id = args.arm or manifest["arms"][0]["id"]
            task_key = args.task or manifest["tasks"][0]["task_key"]
            derived_id = args.derived_run_id or f"replay-{args.run_id}-{uuid.uuid4().hex[:6]}"
            source = AttemptIdentity(
                run_id=args.run_id,
                arm_id=arm_id,
                task_key=task_key,
                repeat=args.repeat,
                attempt_number=args.attempt,
            )
            execution = replay_attempt(
                source,
                derived_id,
                use_local_images=args.use_local_images,
                runs_dir=args.runs_dir,
                tasks_root=args.tasks_root,
            )
            outcome = execution.record.outcome if execution.record else "interrupted"
            images = "local" if args.use_local_images else "frozen"
            print(f"derived_run_id={derived_id} outcome={outcome} images={images}")
            return 0

        if args.command == "report":
            run_dir = args.runs_dir / args.run_id
            if not (run_dir / "manifest.json").is_file():
                print(f"Error: manifest not found for run {args.run_id!r}")
                return 1
            json_path, md_path = write_report(run_dir)
            if args.json:
                print(json_path.read_text(encoding="utf-8"), end="")
            else:
                print(md_path.read_text(encoding="utf-8"), end="")
            return 0

        if args.command == "diff":
            run_a, arm_a = _parse_arm_selector(args.arm_a)
            run_b, arm_b = _parse_arm_selector(args.arm_b)
            comp = compare(
                load_arm(args.runs_dir / run_a, arm_a),
                load_arm(args.runs_dir / run_b, arm_b),
            )
            payload = {
                "run_id": f"{run_a}:{arm_a}_vs_{run_b}:{arm_b}",
                "name": "diff",
                "mode": "report",
                "split": "",
                "config_hash": "",
                "unresolved_holds": 0,
                "arms": [],
                "comparison": {
                    "planned_pairs": comp.planned_pairs,
                    "valid_pairs": comp.valid_pairs,
                    "planned_tasks": comp.planned_tasks,
                    "matched_tasks": comp.matched_tasks,
                    "pair_coverage": comp.pair_coverage,
                    "task_coverage": comp.task_coverage,
                    "provisional": comp.provisional,
                    "dropped": {f"{k[0]}#{k[1]}": v for k, v in comp.dropped.items()},
                    "task_differences_pp": dict(comp.task_differences_pp),
                    "difference_pp": {
                        "mean": comp.difference_pp.mean,
                        "interval": comp.difference_pp.interval,
                        "seed": comp.difference_pp.seed,
                        "samples": comp.difference_pp.samples,
                        "warnings": list(comp.difference_pp.warnings),
                    },
                },
            }
            if args.json:
                print(render_json(payload), end="")
            else:
                print(render_markdown(payload), end="")
            return 0

        if args.command == "validate-pack":
            from harness.validate_pack import validate_pack

            results = validate_pack(args.pack, write_inventory=args.write_inventory)
            print(f"Validated {len(results)} tasks in {args.pack}")
            return 0

        if args.command == "doctor":
            from harness.doctor import format_doctor_report, run_offline_doctor

            report = run_offline_doctor(runs_dir=args.runs_dir)
            if not report.ok or not args.live:
                print(format_doctor_report(report, as_json=args.json), end="")
                return 0 if report.ok else 1
            probe = _probe(args)
            if args.json:
                print(json.dumps({**report.to_dict(), "probe": probe, "ok": probe["ok"]}, indent=2))
            else:
                print(format_doctor_report(report), end="")
                print("Provider probe", json.dumps(probe))
            return 0 if probe["ok"] else 1

    except LLMError as exc:
        print(f"Provider check failed ({type(exc).__name__})")
        return 1
    except (PlanError, ReplayError, ValueError, FileNotFoundError) as exc:
        print(f"Error: {exc}")
        return 1
    except Exception as exc:
        print(f"Error: {type(exc).__name__}: {exc}")
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
