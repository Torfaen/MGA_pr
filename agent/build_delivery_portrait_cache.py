"""Build the versioned local-feature cache used by role-requirement deliveries."""

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from portrait_features import prepare_feature_cache


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, default=Path(__file__).resolve().parents[1] / "assets/resource/units_info")
    parser.add_argument("--cache-dir", type=Path)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    library = args.library.resolve()
    mapping = json.loads((library / "idmap.json").read_text(encoding="utf-8"))
    paths = {p for row in mapping["rows"] for p in row["portrait"]["paths"]}
    started = time.perf_counter()
    _, result = prepare_feature_cache(library, paths, cache_dir=args.cache_dir, force=args.force)
    result["seconds"] = round(time.perf_counter() - started, 3)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
