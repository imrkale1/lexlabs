"""The capability registry, and the check that the screen and the backend still agree.

The registry is built from the web server's own code, so it can't fall behind. The screen says what
it uses in screen/contract.json, and it can only see the fields listed there.

`python -m lexlabs.capabilities` prints: how many are live, wired up, breaking, and not used yet.
It ends with an error if anything is breaking, so it can block a merge.
"""
import hashlib
import json
import sys

from .server import SCREEN, create_app

CONTRACT = SCREEN / "contract.json"


def _fields(schema: dict, all_schemas: dict, path="") -> dict[str, dict]:
    """Every field in a schema as a path, such as plan.numbers[].value."""
    if "$ref" in schema:
        schema = all_schemas[schema["$ref"].split("/")[-1]]
    for choice in schema.get("anyOf", []):
        if choice.get("type") != "null":
            return _fields(choice, all_schemas, path)
    if schema.get("type") == "array":
        return _fields(schema["items"], all_schemas, f"{path}[]")
    found = {path: schema} if path else {}
    for name, part in schema.get("properties", {}).items():
        found |= _fields(part, all_schemas, f"{path}.{name}".lstrip("."))
    return found


def registry(app=None) -> dict:
    """Every capability: what it takes, what it gives back, and a version."""
    api = (app or create_app(lambda: None, ":memory:", [])).openapi()
    schemas, found = api.get("components", {}).get("schemas", {}), {}
    for path, methods in api["paths"].items():
        for method, op in methods.items():
            body = op.get("requestBody", {}).get("content", {}).get("application/json", {})
            body = body.get("schema", {})
            real = schemas[body["$ref"].split("/")[-1]] if "$ref" in body else body
            answer = op["responses"]["200"]["content"]["application/json"]["schema"]
            gives = _fields(answer, schemas)
            found[f"{method.upper()} {path}"] = {
                "about": op.get("description", ""),
                "takes": sorted(real.get("properties", {})),
                "needs": sorted(real.get("required", [])),
                "gives": sorted(gives),
                "values": {p: s["enum"] for p, s in gives.items() if "enum" in s}}
    version = hashlib.sha256(json.dumps(found, sort_keys=True).encode()).hexdigest()[:12]
    return {"version": version, "capabilities": found}


def check(registry: dict, contract: dict) -> dict:
    """Compare what the backend offers with what the screen uses."""
    live, breaking = registry["capabilities"], []
    for name, use in contract.items():
        if name not in live:
            breaking.append(f"{name}: no longer exists")
            continue
        offer = live[name]
        breaking += [f"{name}: no longer gives {f}" for f in use["reads"]
                     if f not in offer["gives"]]
        breaking += [f"{name}: no longer takes {f}" for f in use["sends"]
                     if f not in offer["takes"]]
        breaking += [f"{name}: now needs {f}" for f in offer["needs"] if f not in use["sends"]]
        for field, known in use.get("values", {}).items():
            breaking += [f"{name}: {field} can now be '{v}'" for v in offer["values"].get(field, [])
                         if v not in known]
    return {"live": len(live), "wired": len([n for n in contract if n in live]),
            "breaking": breaking, "not_used_yet": sorted(set(live) - set(contract)),
            "fields_not_used_yet": sorted(
                f"{n}: {f}" for n, use in contract.items() if n in live
                for f in live[n]["gives"]
                if f not in use["reads"] and not any(g.startswith((f + ".", f + "["))
                                                     for g in live[n]["gives"]))}


def main():
    found = registry()
    result = check(found, json.loads(CONTRACT.read_text()))
    print(f"Registry {found['version']}: {result['live']} live, {result['wired']} wired, "
          f"{len(result['breaking'])} breaking")
    for title, key in (("BREAKING", "breaking"), ("Not used yet", "not_used_yet"),
                       ("Fields not used yet", "fields_not_used_yet")):
        for line in result[key]:
            print(f"  {title}: {line}")
    sys.exit(1 if result["breaking"] else 0)


if __name__ == "__main__":
    main()
