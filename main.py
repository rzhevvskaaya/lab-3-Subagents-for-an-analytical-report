#!/usr/bin/env python3
"""Command-line interface. The user talks only to the main agent.

Usage:
    python main.py --data data/energy_deu_fra_pol_2010_2023.csv \
        --request "Compare the structure of electricity generation in Germany, France and Poland ..."

There is deliberately no option to pick, configure or run a subagent: the main
agent decides which executors to call and what to ask them.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from report_agent.config import SUPPORTED_FAILURES, Settings
from report_agent.orchestrator import generate_report


def parse_args(argv=None):
    p = argparse.ArgumentParser(
        description="Analytical report agent: give it a CSV and describe the report you need.",
    )
    p.add_argument("--data", required=True, help="Input CSV file")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--request", help="What report you need, in natural language")
    g.add_argument("--request-file", help="Text file with the request")
    p.add_argument("--out", default="runs", help="Output folder for runs (default: runs)")
    p.add_argument("--quiet", action="store_true", help="Do not echo the delegation log to the console")
    p.add_argument(
        "--simulate-failure",
        action="append",
        choices=sorted(SUPPORTED_FAILURES),
        default=[],
        help="TESTING ONLY: make a service fail (web_search, fetch_page, data) to check error handling",
    )
    return p.parse_args(argv)


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):  # Windows consoles default to cp1251/cp866
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    args = parse_args(argv)
    if args.request_file:
        request = Path(args.request_file).read_text(encoding="utf-8")
    elif args.request:
        request = args.request
    else:
        print("Describe the analytical report you need (finish with an empty line):")
        lines = []
        for line in sys.stdin:
            if not line.strip():
                break
            lines.append(line)
        request = "".join(lines)

    settings = Settings.from_env()
    settings.simulate_failures |= set(args.simulate_failure)

    outcome = generate_report(request, args.data, out_dir=args.out, settings=settings, echo=not args.quiet)

    print("\n" + "=" * 72)
    print(outcome.final_message.strip() or "(no final message)")
    print("-" * 72)
    print(f"Status:       {outcome.status}")
    print(f"HTML report:  {outcome.report_html}")
    print(f"MD report:    {outcome.report_md}")
    print(f"Log:          {outcome.log_path}")
    if outcome.verification:
        v = outcome.verification
        print(f"Verification: {'passed' if v['ok'] else 'issues: ' + '; '.join(v['issues'])}")
    return 0 if outcome.status != "failed" else 1


if __name__ == "__main__":
    sys.exit(main())
