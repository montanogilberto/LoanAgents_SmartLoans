"""Offline: train and evaluate the payment-capacity model on an exported dataset.

    python scripts/train_capacity_model.py dataset.json [--target-bad-rate 0.10] [--out report.json]

dataset.json is the backend's POST /loan-risk-snapshots action "dataset" answer (ids and
numbers only). Prints a report; changes nothing. A person decides whether to publish a
new CAPACITY policy version from it.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from smart_score.model.evaluate import run  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("dataset")
    parser.add_argument("--target-bad-rate", type=float, default=0.10)
    parser.add_argument("--out")
    args = parser.parse_args()
    data = json.loads(Path(args.dataset).read_text(encoding="utf-8"))
    rows = data.get("loanRiskSnapshots", data) if isinstance(data, dict) else data
    report = run(rows, args.target_bad_rate)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
