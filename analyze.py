"""Robinhood trade report. Usage:
    python analyze.py            latest run
    python analyze.py --run ID   one run
    python analyze.py --all      every run"""
import argparse

import journal_report

if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Trade report for the Robinhood bot.")
    ap.add_argument("--run", help="a specific run id")
    ap.add_argument("--all", action="store_true", help="every run in the database")
    a = ap.parse_args()
    print(journal_report.build_report(run=a.run, all_runs=a.all))
