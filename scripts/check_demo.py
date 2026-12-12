"""Check the exact demo entry point without opening the real database."""
import sys
from pathlib import Path


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from importlib.metadata import version
    import psutil
    import streamlit_app
    from presentation import read_experiment
    from pdf_report import experiment_pdf
    if tuple(map(int, version("streamlit").split(".")[:2])) < (1, 52):
        raise SystemExit("Streamlit >=1.52 required")
    report, _ = read_experiment("Расширенная выборка")
    if not experiment_pdf(report).startswith(b"%PDF-"):
        raise SystemExit("PDF failed")
    print("Demo ready")


if __name__ == "__main__":
    main()
