"""Hand labels: you are the judge that counts (SPEC section 12).

The Assessor is a Claude model and so is one Talker candidate, so it may favor
answers that sound like its own. Export turns evenly from each candidate, shuffled,
with model names removed. Label them, then compare the Assessor with your labels
separately for each candidate.
"""

from __future__ import annotations

import csv
import json
import random
from pathlib import Path

from phaedrus.harness.run import Run

STATES = ("untested", "shaky", "wrong_turn", "solid")
GAP_THAT_MATTERS = 0.05


def export(runs: list[Run], out: Path, *, total: int = 60, seed: int = 0) -> int:
    """Write `labels.csv` to fill in and `labels_key.json` to keep closed. Returns the count."""
    rng = random.Random(seed)
    by_talker: dict[str, list[dict]] = {}
    for run in runs:
        said_before = run.opening_text
        for exchange in run.exchanges:
            if exchange.assessment:
                by_talker.setdefault(run.talker, []).append(
                    {
                        "topic": run.topic,
                        "agent_said": said_before,
                        "caller_said": exchange.caller_text,
                        "talker": run.talker,
                        "assessor": exchange.assessment["state"],
                    }
                )
            said_before = exchange.agent_text or said_before

    each = total // max(len(by_talker), 1)
    picked = [t for turns in by_talker.values() for t in rng.sample(turns, min(each, len(turns)))]
    rng.shuffle(picked)

    with (out / "labels.csv").open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["id", "topic", "agent_said", "caller_said", "your_label"])
        for n, turn in enumerate(picked):
            writer.writerow([n, turn["topic"], turn["agent_said"], turn["caller_said"], ""])
    key = {str(n): {"talker": t["talker"], "assessor": t["assessor"]} for n, t in enumerate(picked)}
    (out / "labels_key.json").write_text(json.dumps(key, indent=1))
    return len(picked)


def agreement(out: Path) -> str:
    """How often the Assessor agreed with your labels, for each candidate."""
    key = json.loads((out / "labels_key.json").read_text())
    agreed: dict[str, list[bool]] = {}
    with (out / "labels.csv").open() as f:
        for row in csv.DictReader(f):
            label = row["your_label"].strip().lower()
            if not label:
                continue
            if label not in STATES:
                raise ValueError(f"row {row['id']}: {label!r} is not one of {', '.join(STATES)}")
            entry = key[row["id"]]
            agreed.setdefault(entry["talker"], []).append(label == entry["assessor"])

    if not agreed:
        return "No labels yet. Fill in the your_label column of labels.csv."
    lines = ["| Candidate | Labeled turns | Assessor agreed with you |", "|---|---|---|"]
    rates = {}
    for name, hits in sorted(agreed.items()):
        rates[name] = sum(hits) / len(hits)
        lines.append(f"| {name} | {len(hits)} | {rates[name]:.0%} |")
    if len(rates) > 1 and max(rates.values()) - min(rates.values()) > GAP_THAT_MATTERS:
        lines += [
            "",
            "The gap is more than 5 points. Rank the candidates on your labels, not the "
            "Assessor's numbers.",
        ]
    return "\n".join(lines)
