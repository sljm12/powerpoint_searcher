"""Generate a harness profile from the public Search example contract."""

import json
import sys
from pathlib import Path


def main() -> None:
    if len(sys.argv) != 2 or sys.argv[1] not in {"cpu", "cuda"}:
        raise SystemExit("Expected backend: cpu or cuda")
    backend = sys.argv[1]
    service = Path(__file__).resolve().parents[1]
    profile = json.loads(
        (service.parent / "search/siglip2.local.example.json").read_text(encoding="utf-8")
    )
    profile["tokenizer_file"] = str(service / "model/tokenizer.json")
    profile["server"] = f"vllm==0.23.0+{'cpu' if backend == 'cpu' else 'cu129'}"
    profile["server_dtype"] = "float32" if backend == "cpu" else "float16"
    destination = service / "profiles" / f"{backend}.json"
    destination.parent.mkdir(exist_ok=True)
    destination.write_text(json.dumps(profile, indent=2) + "\n", encoding="utf-8")
    print(f"Harness profile: {destination}")


if __name__ == "__main__":
    main()
