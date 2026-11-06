import math

from .types import InvalidData


FIELDS = ("intent", "reference", "product", "quantities", "dates", "sentiment", "urgency", "amounts", "language")
INTENTS = ("order_status", "refund", "shipping", "product_question")


def obj(properties):
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def nullable(kind, **extra):
    return {"type": [kind, "null"], **extra}


EXTRACTION = obj({
    "intent": nullable("string", enum=[*INTENTS, None]),
    "reference": nullable("string"), "product": nullable("string"),
    "quantities": nullable("array", items={"type": "integer", "minimum": 1}, minItems=1),
    "dates": nullable("array", items={"type": "string", "minLength": 1}, minItems=1),
    "sentiment": nullable("string", enum=["positive", "neutral", "upset", None]),
    "urgency": nullable("string", enum=["urgent", "normal", None]),
    "amounts": nullable("array", items=obj({"value": {"type": "string", "pattern": r"^\d+(?:\.\d{1,2})?$"}, "currency": nullable("string", enum=["USD", "EUR", "GBP", None])}), minItems=1),
    "language": nullable("string"),
    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    "ambiguities": {"type": "array", "items": {"type": "string", "minLength": 1}},
    "evidence": obj({field: nullable("string", minLength=1) for field in FIELDS}),
})


DRAFT = obj({"fact_ids": {"type": "array", "items": {"type": "string"}, "minItems": 2},
             "tone": {"type": "string", "enum": ["neutral", "warm", "brief"]}})
VERIFICATION = obj({"supported": {"type": "boolean"}, "answers_ask": {"type": "boolean"},
                    "customer_upset": {"type": "boolean"},
                    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                    "issues": {"type": "array", "items": {"type": "string"}}})


def validate(data, schema, path="result"):
    """The deliberately small JSON Schema subset used by this application."""
    import re
    kind = schema["type"]
    kinds = kind if isinstance(kind, list) else [kind]
    checks = {
        "null": data is None,
        "object": isinstance(data, dict),
        "array": isinstance(data, list),
        "string": isinstance(data, str),
        "integer": type(data) is int,
        "number": type(data) in (int, float) and math.isfinite(data),
        "boolean": type(data) is bool,
    }
    if not any(checks[k] for k in kinds):
        raise InvalidData(path + ": wrong type")
    if "enum" in schema and data not in schema["enum"]:
        raise InvalidData(path + ": invalid value")
    if data is None:
        return
    if isinstance(data, dict):
        if set(data) != set(schema["properties"]):
            raise InvalidData(path + ": missing or unexpected fields")
        for key, value in data.items():
            validate(value, schema["properties"][key], path + "." + key)
    elif isinstance(data, list):
        if len(data) < schema.get("minItems", 0) or len(data) > 100:
            raise InvalidData(path + ": invalid array length")
        for item in data:
            validate(item, schema["items"], path + "[]")
    elif isinstance(data, str):
        if len(data) < schema.get("minLength", 0) or len(data) > 20000:
            raise InvalidData(path + ": invalid string length")
        if "pattern" in schema and not re.fullmatch(schema["pattern"], data):
            raise InvalidData(path + ": invalid format")
    elif type(data) in (int, float):
        if data < schema.get("minimum", -math.inf) or data > schema.get("maximum", math.inf):
            raise InvalidData(path + ": outside range")
