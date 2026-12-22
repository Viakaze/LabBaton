"""Tiny deterministic plumbing check. No real data, ML libraries or training."""
import json
import random
from pathlib import Path

if __name__ == "__main__":
    rng = random.Random(42)
    values = [rng.random() for _ in range(32)]
    result = {"seed": 42, "samples": len(values), "mean": sum(values) / len(values)}
    Path("metrics.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print("Wrote metrics.json")
