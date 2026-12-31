"""Compatibility entry point for the original B1 review commands."""

import argparse

from harness.export import export_run
from harness.export import prepare as prepare

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id")
    parser.add_argument(
        "--publish-reviewed",
        action="store_true",
        help="Publish a matching candidate after manual inspection",
    )
    args = parser.parse_args()
    print(export_run(args.run_id, publish=args.publish_reviewed))
