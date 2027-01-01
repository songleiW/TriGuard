"""Run a disposable end-to-end check of the example and CSV pipeline."""
import csv
from pathlib import Path
import subprocess
import sys
import tempfile

from demo import run

ROOT = Path(__file__).resolve().parents[1]


def main():
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        answers = run()
        if [(r["cycle"], r["flow"], r["uploaded_edges"]) for r in answers] != [(1,1,6),(0,2,1)]:
            sys.exit("example failed")
        for mode in ("smoke", "summarize"):
            subprocess.run([sys.executable, str(ROOT / "scripts/experiments.py"), mode, "--out", tmp], check=True)
        with (folder / "ablation.csv").open() as source:
            if len(list(csv.DictReader(source))) != 16:
                sys.exit("missing smoke configurations")
        subprocess.run([sys.executable, str(ROOT / "scripts/plot.py"), "--out", tmp, "--tex-only"], check=True)
        if not (folder / "scan.tex").is_file():
            sys.exit("plot source missing")
    print("Verified G6, G7, upload reuse, 16 smoke trials, CSV summaries and plot export.")


if __name__ == "__main__":
    main()
