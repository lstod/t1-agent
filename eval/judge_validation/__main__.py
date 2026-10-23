from __future__ import annotations

import argparse
import sys
from pathlib import Path

from eval.judge_validation import HERE, Invalid, validate


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m eval.judge_validation")
    parser.add_argument("--dir", type=Path, default=HERE)
    args = parser.parse_args(argv)
    try:
        result = validate(args.dir)
    except Invalid as e:
        print(e)
        return 1
    dims = ", ".join(f"{d} sensitivity {v['sensitivity'][0]}/{v['sensitivity'][1]} specificity "
                     f"{v['specificity'][0]}/{v['specificity'][1]}" for d, v in result["dimensions"].items())
    print(f"passed: {result['passed']}; {dims}; {result['model_calls']} model calls, ${result['cost_usd']:.4f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
