"""Versioned semantic field mapping shared with browser-side form tooling."""
from __future__ import annotations

import json
from pathlib import Path
import re
from collections.abc import Mapping


_TAXONOMY_PATH = Path(__file__).resolve().parents[2] / "contracts" / "semantic_field_taxonomy.v1.json"
_SCHEMA = "mjobs.semantic-field-taxonomy"
_VERSION = 1
_NORMALIZE = re.compile(r"[^a-z0-9]+")
_SOURCES = (
    "labels", "label", "name", "id", "placeholder", "aria_label",
    "nearby_text", "section_heading", "fieldset_legend",
)


def _load_taxonomy():
    try:
        raw = json.loads(_TAXONOMY_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError("The semantic form field taxonomy is unavailable") from error
    if (not isinstance(raw, dict) or raw.get("schema") != _SCHEMA
            or raw.get("version") != _VERSION or not isinstance(raw.get("fields"), list)):
        raise RuntimeError("The semantic form field taxonomy has an unsupported version")
    offline_policy = raw.get("offline_policy")
    if (not isinstance(offline_policy, dict)
            or offline_policy.get("opt_in_required") is not True
            or offline_policy.get("verified_entries_only") is not True
            or any(not isinstance(offline_policy.get(key), int) or offline_policy[key] < 1
                   for key in ("max_cache_entries", "max_cache_bytes", "max_value_characters", "max_age_seconds"))):
        raise RuntimeError("The semantic form field taxonomy has an invalid offline policy")
    fields = {}
    for item in raw["fields"]:
        if (not isinstance(item, dict) or not isinstance(item.get("id"), str)
                or item["id"] in fields or item.get("classification") not in {"standard", "sensitive"}
                or not isinstance(item.get("offline_allowed"), bool)
                or not isinstance(item.get("aliases"), list)
                or any(not isinstance(alias, str) or not alias.strip() for alias in item["aliases"])
                or (item["offline_allowed"] and item["classification"] != "standard")):
            raise RuntimeError("The semantic form field taxonomy contains an invalid field")
        aliases = tuple(_NORMALIZE.sub(" ", alias.casefold()).strip() for alias in item["aliases"])
        fields[item["id"]] = {
            "id": item["id"],
            "classification": item["classification"],
            "offline_allowed": item["offline_allowed"],
            "aliases": aliases,
        }
    if not fields:
        raise RuntimeError("The semantic form field taxonomy is empty")
    return fields


_FIELDS = _load_taxonomy()


def semantic_contract_version() -> int:
    return _VERSION


def map_semantic_field(metadata: Mapping) -> dict | None:
    """Map safe control metadata to one unambiguous taxonomy entry."""
    if not isinstance(metadata, Mapping):
        return None
    values = []
    for source in _SOURCES:
        value = metadata.get(source)
        if isinstance(value, str):
            values.append(value)
        elif isinstance(value, (list, tuple)):
            values.extend(item for item in value if isinstance(item, str))
    matches = set()
    for value in values:
        text = _NORMALIZE.sub(" ", value.casefold()).strip()
        if not text:
            continue
        padded = f" {text} "
        candidate_lengths = {
            item["id"]: max(
                (len(alias.split()) for alias in item["aliases"] if f" {alias} " in padded),
                default=0,
            )
            for item in _FIELDS.values()
        }
        longest = max(candidate_lengths.values(), default=0)
        matches.update(field_id for field_id, length in candidate_lengths.items()
                       if length == longest and length > 0)
    if len(matches) != 1:
        return None
    return _FIELDS[next(iter(matches))]
