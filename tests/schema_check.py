"""Strict checker for the JSON Schema subset used in ``schemas/``. Test support only.

An unknown keyword raises an error, so a rule in a schema can never be silently ignored.
"""

import re


ANNOTATIONS = {"$schema", "$defs", "title", "description"}
KEYWORDS = ANNOTATIONS | {
    "$ref", "type", "enum", "const", "required", "properties", "additionalProperties", "items",
    "minItems", "maxItems", "minimum", "maximum", "minLength", "pattern", "allOf", "anyOf", "not", "if", "then",
}
TYPES = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
}


def _equal(left, right):
    return left == right and isinstance(left, bool) == isinstance(right, bool)


def check_schema(schema, root=None):
    """Reject unknown keywords and unresolvable references anywhere in a schema."""
    root = schema if root is None else root
    unknown = set(schema) - KEYWORDS
    if unknown:
        raise ValueError(f"unsupported schema keywords: {sorted(unknown)}")
    if "$ref" in schema:
        _resolve(schema["$ref"], root)
    for group in ("$defs", "properties"):
        for child in schema.get(group, {}).values():
            check_schema(child, root)
    for key in ("items", "not", "if", "then"):
        if key in schema:
            check_schema(schema[key], root)
    for key in ("allOf", "anyOf"):
        for child in schema.get(key, []):
            check_schema(child, root)
    if schema.get("additionalProperties", False) is not False:
        raise ValueError("only additionalProperties: false is supported")
    if ("if" in schema) != ("then" in schema):
        raise ValueError("if and then must be used together")


def _resolve(reference, root):
    prefix = "#/$defs/"
    if not reference.startswith(prefix):
        raise ValueError(f"unsupported reference: {reference}")
    return root["$defs"][reference[len(prefix):]]


def errors(value, schema, root=None, path="$"):
    """Return every violation as text; an empty list means the value is valid."""
    root = schema if root is None else root
    found = []

    def fail(message):
        found.append(f"{path}: {message}")

    def descend(child, child_schema, suffix=""):
        found.extend(errors(child, child_schema, root, path + suffix))

    if "$ref" in schema:
        descend(value, _resolve(schema["$ref"], root))
    if "type" in schema:
        names = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(TYPES[name](value) for name in names):
            fail(f"expected {names}")
    if "enum" in schema and not any(_equal(value, item) for item in schema["enum"]):
        fail("value is not allowed")
    if "const" in schema and not _equal(value, schema["const"]):
        fail("value differs from the constant")
    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                fail(f"missing {key}")
        for key, child in value.items():
            if key in schema.get("properties", {}):
                descend(child, schema["properties"][key], f".{key}")
            elif schema.get("additionalProperties") is False:
                fail(f"unexpected {key}")
    if isinstance(value, list):
        if not schema.get("minItems", 0) <= len(value) <= schema.get("maxItems", len(value)):
            fail("wrong number of items")
        if "items" in schema:
            for index, child in enumerate(value):
                descend(child, schema["items"], f"[{index}]")
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            fail("too short")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            fail("wrong format")
    if TYPES["number"](value):
        if value < schema.get("minimum", value) or value > schema.get("maximum", value):
            fail("out of range")
    for child in schema.get("allOf", []):
        descend(value, child)
    if "anyOf" in schema and not any(not errors(value, child, root, path) for child in schema["anyOf"]):
        fail("matches no alternative")
    if "not" in schema and not errors(value, schema["not"], root, path):
        fail("matches a forbidden form")
    if "if" in schema and not errors(value, schema["if"], root, path):
        descend(value, schema["then"])
    return found
