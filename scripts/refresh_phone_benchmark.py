"""Generate and run the isolated Excel-phone benchmark corpus."""
from demo.scripts.generate_benchmark_phones import generate
from evaluation.benchmark import report_md, run_benchmark
from scripts.bootstrap import bootstrap


def main():
    archive = generate()
    print(f"Архив КП создан: {archive}")
    bootstrap("benchmark", reset=True)
    report = run_benchmark()
    print(report_md(report))


if __name__ == "__main__":
    main()
