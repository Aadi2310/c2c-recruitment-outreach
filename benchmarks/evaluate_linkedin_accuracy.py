"""Evaluate strict LinkedIn post filtering against a manually labeled public-post sample."""
from __future__ import annotations

import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from linkedin_scraper import matches_strict_filter


DATA = Path(__file__).with_name("real_world_linkedin_posts.csv")


def main() -> int:
    rows = list(csv.DictReader(DATA.open(encoding="utf-8-sig", newline="")))
    counts = {key: 0 for key in ("tp", "fp", "tn", "fn")}
    errors = []
    for row in rows:
        expected = row["expected_eligible"] == "1"
        actual = matches_strict_filter(row["excerpt"], "jane_doe", row["role"]).ok
        key = "tp" if expected and actual else "fn" if expected else "fp" if actual else "tn"
        counts[key] += 1
        if expected != actual:
            errors.append((row["id"], expected, actual))

    total = len(rows)
    correct = counts["tp"] + counts["tn"]
    accuracy = correct / total if total else 0.0
    precision = counts["tp"] / (counts["tp"] + counts["fp"]) if counts["tp"] + counts["fp"] else 0.0
    recall = counts["tp"] / (counts["tp"] + counts["fn"]) if counts["tp"] + counts["fn"] else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if precision + recall else 0.0
    print(f"Posts: {total}; correct: {correct}; accuracy: {accuracy:.1%}")
    print(f"Precision: {precision:.1%}; recall: {recall:.1%}; F1: {f1:.1%}")
    print(f"TP={counts['tp']} FP={counts['fp']} TN={counts['tn']} FN={counts['fn']}")
    for sample_id, expected, actual in errors:
        print(f"MISCLASSIFIED {sample_id}: expected eligible={expected}, got={actual}")
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
