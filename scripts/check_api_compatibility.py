"""Fail when a change could break a client of the frozen /api/v1.

``contracts/openapi/api-v1-frozen.json`` was written once and no script regenerates it. Every
schema a request or answer refers to is resolved first, so a change inside a shared schema counts.

What a client sends must stay the same. An answer may gain a documented status, or a schema where
the frozen contract documents none. Error answers are not compared: the frozen contract describes
the framework's default body, which the API has never sent.
"""

import json
from pathlib import Path
from typing import Any, cast

ROOT = Path(__file__).resolve().parents[1]
FROZEN = ROOT / "contracts/openapi/api-v1-frozen.json"
CURRENT = ROOT / "contracts/openapi/v2.0.0.json"
SENT_BY_THE_CLIENT = ("parameters", "requestBody", "security")


def _resolved(document: dict[str, Any], node: Any) -> Any:
    """``node`` with every reference replaced by the schema it names."""
    if isinstance(node, list):
        return [_resolved(document, item) for item in node]
    if not isinstance(node, dict):
        return node
    if "$ref" in node:
        name = str(node["$ref"]).removeprefix("#/components/schemas/")
        return _resolved(document, document["components"]["schemas"][name])
    return {key: _resolved(document, value) for key, value in node.items()}


def _answer_schema(document: dict[str, Any], response: dict[str, Any]) -> Any:
    return _resolved(document, response.get("content", {}).get("application/json", {})).get(
        "schema"
    )


def incompatibilities(frozen: dict[str, Any], current: dict[str, Any]) -> list[str]:
    found: list[str] = []
    for path, operations in frozen["paths"].items():
        for method, promised in operations.items():
            name = f"{method.upper()} {path}"
            offered = current["paths"].get(path, {}).get(method)
            if offered is None:
                found.append(f"{name}: removed")
                continue
            found += [
                f"{name}: changed {part}"
                for part in SENT_BY_THE_CLIENT
                if _resolved(frozen, promised.get(part)) != _resolved(current, offered.get(part))
            ]
            for status, response in promised["responses"].items():
                if not status.startswith("2"):
                    continue
                schema = _answer_schema(frozen, response)
                if status not in offered["responses"]:
                    found.append(f"{name}: no longer answers {status}")
                elif schema and schema != _answer_schema(current, offered["responses"][status]):
                    found.append(f"{name}: changed the {status} answer")
    return found


def _load(path: Path) -> dict[str, Any]:
    return cast(dict[str, Any], json.loads(path.read_text()))


def main() -> None:
    found = incompatibilities(_load(FROZEN), _load(CURRENT))
    if found:
        raise SystemExit("Incompatible /api/v1 change:\n" + "\n".join(found))
    print("Frozen /api/v1 compatibility: PASS")


if __name__ == "__main__":
    main()
