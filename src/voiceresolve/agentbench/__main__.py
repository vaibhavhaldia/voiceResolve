"""Inspect and validate local AgentBench dataset releases."""

import argparse
from dataclasses import asdict
import json
from pathlib import Path

from .registry import DatasetRegistry
from .schema import DatasetError, SPLITS


def main() -> None:
    parser = argparse.ArgumentParser(description="VoiceResolve AgentBench dataset registry")
    parser.add_argument("--root", type=Path, default=Path("datasets"))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="List registered dataset releases")
    validate = commands.add_parser("validate", help="Verify manifests, case schema and audio integrity")
    validate.add_argument("dataset", nargs="?")
    validate.add_argument("--version")
    show = commands.add_parser("show", help="Show independently authored dataset cases")
    show.add_argument("dataset")
    show.add_argument("--version")
    show.add_argument("--split", choices=SPLITS)
    show.add_argument("--case")
    show.add_argument("--limit", type=int)
    register = commands.add_parser("register", help="Validate and register an immutable release")
    register.add_argument("manifest", type=Path)
    args = parser.parse_args()
    registry = DatasetRegistry(args.root)
    try:
        if args.command == "list":
            result = [asdict(entry) for entry in registry.entries()]
        elif args.command == "validate":
            if args.version and not args.dataset:
                parser.error("--version requires a dataset ID")
            datasets = (registry.load(args.dataset, args.version),) if args.dataset else registry.validate_all()
            result = {"valid": True, "datasets": [dataset.summary() for dataset in datasets]}
        elif args.command == "show":
            if args.limit is not None and args.limit < 1:
                parser.error("--limit must be positive")
            dataset = registry.load(args.dataset, args.version)
            cases = [case for case in dataset.cases
                     if (not args.split or args.split == case.split)
                     and (not args.case or args.case == case.case_id)]
            if args.case and not cases:
                raise DatasetError(f"Unknown case: {args.case}")
            result = {**dataset.summary(), "directory": str(dataset.manifest_path.parent),
                      "selected_cases": len(cases),
                      "items": [asdict(case) for case in cases[:args.limit]]}
        else:
            result = asdict(registry.register(args.manifest))
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except DatasetError as error:
        raise SystemExit(f"DatasetError: {error}") from None


if __name__ == "__main__":
    main()
