"""Load the generated windows and describe them.

    python ml/dataset.py                 # class balance and size of data/episodes
    python ml/dataset.py --md            # the same, as Markdown tables (pasted into DATA.md)
"""
import argparse
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
SERVICES = ["users", "orders", "payments"]


def load_windows(data_dir: str | Path = DATA) -> pd.DataFrame:
    """Every window of every finished episode, in episode and window order."""
    paths = sorted(Path(data_dir, "episodes").glob("ep_*.parquet"))
    if not paths:
        raise FileNotFoundError(f"no episodes in {data_dir}/episodes; run python ml/generate.py first")
    df = pd.concat([pd.read_parquet(p) for p in paths], ignore_index=True)
    return df.sort_values(["meta_episode", "meta_window"]).reset_index(drop=True)


def telemetry_columns(df: pd.DataFrame) -> list[str]:
    """Raw telemetry columns: '<service>__<name>'. Labels (label_*) and bookkeeping (meta_*) are never in here."""
    return [c for c in df.columns if "__" in c and c.split("__")[0] in SERVICES]


def describe(df: pd.DataFrame, md: bool = False) -> str:
    eps = df.groupby("meta_episode").first()
    parts = [
        f"episodes: {len(eps)}, windows: {len(df)}, telemetry columns: {len(telemetry_columns(df))}",
        f"incident windows: {int(df.label_is_incident.sum())} ({df.label_is_incident.mean():.1%}), "
        f"normal windows: {int((~df.label_is_incident).sum())}",
    ]
    tables = {
        "episodes by injected fault": eps["meta_episode_fault"].value_counts(),
        "episodes by target": eps["meta_episode_target"].value_counts(),
        "episodes by decoy": eps["meta_decoy"].value_counts(),
        "windows by label_fault_type": df["label_fault_type"].value_counts(),
        "windows by label_faulty_service": df["label_faulty_service"].value_counts(),
    }
    for title, counts in tables.items():
        if md:
            parts += ["", f"**{title}**", "", "| value | count | share |", "|---|---|---|"]
            parts += [f"| {k} | {v} | {v / counts.sum():.1%} |" for k, v in counts.items()]
        else:
            parts += ["", title] + [f"  {k:20} {v:6} {v / counts.sum():6.1%}" for k, v in counts.items()]
    return "\n".join(parts)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(DATA))
    ap.add_argument("--md", action="store_true")
    args = ap.parse_args()
    print(describe(load_windows(args.data), md=args.md))
    return 0


if __name__ == "__main__":
    sys.exit(main())
