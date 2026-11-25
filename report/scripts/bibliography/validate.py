"""Validation helpers shared by bibliography and research commands."""

import re

TYPES = {"journal", "conference", "book", "thesis", "online", "preprint"}
KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
DOI_RE = re.compile(r"^10\.\d{4,9}/\S+$", re.I)


class ValidationError(ValueError):
    pass


def normalize_doi(value):
    if value is None:
        return None
    value = str(value).strip()
    value = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", value, flags=re.I)
    return value.lower().rstrip(".")


def validate_metadata(data, path="metadata.json"):
    errors = []
    for field in ("schema_version", "key", "type", "title", "authors", "year", "verification", "overrides"):
        if field not in data:
            errors.append(f"missing required field '{field}'")
    if data.get("schema_version") != 1:
        errors.append("schema_version must be 1")
    if not KEY_RE.fullmatch(str(data.get("key", ""))):
        errors.append("key is not stable/safe")
    if data.get("type") not in TYPES:
        errors.append(f"type must be one of: {', '.join(sorted(TYPES))}")
    authors = data.get("authors")
    if (not isinstance(authors, list)
            or (data.get("type") != "online" and not authors)
            or any(not isinstance(a, dict) or not a.get("family") for a in authors)):
        errors.append("authors must be a list with a non-empty family name (online sources may be anonymous)")
    if data.get("year") is not None and (not isinstance(data.get("year"), int) or not 1000 <= data["year"] <= 9999):
        errors.append("year must be a four-digit integer or null")
    if not isinstance(data.get("overrides"), dict):
        errors.append("overrides must be an object")
    doi = normalize_doi(data.get("doi"))
    if doi and not DOI_RE.fullmatch(doi):
        errors.append("doi has invalid syntax")
    if data.get("type") == "online" and data.get("url") and not data.get("accessed_at"):
        errors.append("online source with URL requires accessed_at")
    if errors:
        raise ValidationError(f"{path}: " + "; ".join(errors))
    normalized = dict(data)
    normalized["doi"] = doi
    return normalized
