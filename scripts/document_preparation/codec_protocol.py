"""Bounded, source-bound JSON transport for the isolated developer codec probe."""
import hashlib
import json


class ProbeProtocolError(ValueError):
    pass


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode_response(source_digest, values, limitations, *, output_budget):
    if type(output_budget) is not int or output_budget <= 0:
        raise ProbeProtocolError("invalid_output_budget")
    encoder = json.JSONEncoder(ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    result = bytearray()
    for chunk in encoder.iterencode({"schema": 1, "source_sha256": source_digest,
                                    "values": values, "limitations": limitations}):
        data = chunk.encode("ascii")
        if len(result) + len(data) > output_budget:
            raise ProbeProtocolError("output_budget_exceeded")
        result.extend(data)
    return bytes(result)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ProbeProtocolError("duplicate_response_key")
        result[key] = value
    return result


def decode_response(raw, *, source_digest, output_budget, value_budget, character_budget, allow_empty=False):
    if any(type(n) is not int or n <= 0 for n in
           (output_budget, value_budget, character_budget)):
        raise ProbeProtocolError("invalid_output_budget")
    if not isinstance(raw, bytes) or len(raw) > output_budget:
        raise ProbeProtocolError("output_budget_exceeded")
    try:
        value = json.loads(raw, object_pairs_hook=_unique)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise ProbeProtocolError("invalid_child_response") from exc
    if (not isinstance(value, dict) or set(value) !=
            {"schema", "source_sha256", "values", "limitations"}
            or type(value["schema"]) is not int or value["schema"] != 1
            or value["source_sha256"] != source_digest):
        raise ProbeProtocolError("response_source_mismatch")
    rows, limitations = value["values"], value["limitations"]
    if (not isinstance(rows, list) or (not rows and not allow_empty) or len(rows) > value_budget
            or not isinstance(limitations, list)
            or any(not isinstance(item, str) or not item for item in limitations)):
        raise ProbeProtocolError("invalid_child_response")
    seen = set()
    characters = 0
    for row in rows:
        if (not isinstance(row, dict) or set(row) != {"location", "text", "kind"}
                or any(not isinstance(row[key], str) for key in row)
                or not row["location"] or row["location"] in seen
                or row["kind"] not in ("text", "number", "formula", "error", "boolean", "date")):
            raise ProbeProtocolError("invalid_child_value")
        seen.add(row["location"])
        characters += len(row["text"])
        if characters > character_budget:
            raise ProbeProtocolError("character_budget_exceeded")
    return rows, limitations


def decode_raster_response(raw, png, *, source_digest, page, pixel_budget, png_budget):
    """Validate child metadata without running a native image decoder in parent."""
    if any(type(n) is not int or n <= 0 for n in (page, pixel_budget, png_budget)):
        raise ProbeProtocolError("invalid_raster_budget")
    if not isinstance(raw, bytes) or len(raw) > 4096 or not isinstance(png, bytes) or len(png) > png_budget:
        raise ProbeProtocolError("raster_output_budget_exceeded")
    try:
        value = json.loads(raw, object_pairs_hook=_unique)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise ProbeProtocolError("invalid_raster_response") from exc
    if (not isinstance(value, dict) or set(value) != {"schema", "source_sha256", "page",
            "width", "height", "raster_sha256"}
            or any(type(value[k]) is not int or value[k] <= 0 for k in ("schema", "page", "width", "height"))
            or value["schema"] != 1 or value["page"] != page
            or value["source_sha256"] != source_digest or value["raster_sha256"] != digest(png)):
        raise ProbeProtocolError("raster_response_mismatch")
    width, height = value["width"], value["height"]
    if (width * height > pixel_budget or len(png) < 33
            or png[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR"
            or int.from_bytes(png[16:20], "big") != width
            or int.from_bytes(png[20:24], "big") != height):
        raise ProbeProtocolError("invalid_raster_dimensions")
    return width, height
