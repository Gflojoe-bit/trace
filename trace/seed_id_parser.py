"""Parse seed_ids produced by trace/templates.py into structured parts.

Grammar (see SEARCH_DB_HANDOFF.md §3):
    <prefix>_<body>[__<instance>]_<direction>
Directions: top|bottom|bot|left|right|up|down (bot is a CB shorthand).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

DIRECTIONS = ("top", "bottom", "bot", "left", "right", "up", "down")

_DIR_RE = re.compile(r"_(" + "|".join(DIRECTIONS) + r")$")
_INSTANCE_RE = re.compile(r"__(\d+)$")


@dataclass
class ParsedSeed:
    seed_id: str
    kind: str                 # XREF | TERM | PE | PE_BUSBAR | PE_WIRE_LABEL | CB | CT | PB | UNKNOWN
    base_id: str              # seed_id minus direction and instance
    direction: Optional[str]  # one of DIRECTIONS or None
    instance: int             # 1 if no __N suffix

    # XREF-only target fields
    xref_kind: Optional[str] = None       # 'same' | 'cross_section' | None
    tgt_section: Optional[int] = None     # None when xref_kind == 'same'
    tgt_page: Optional[int] = None
    tgt_pin: Optional[str] = None         # dotted form, e.g. '4.1.2' or '8.10.120V.6'


def _split_dir_instance(seed_id: str) -> tuple[str, Optional[str], int]:
    """Return (body_without_dir_or_instance, direction, instance)."""
    body = seed_id
    direction = None
    m = _DIR_RE.search(body)
    if m:
        direction = m.group(1)
        body = body[: m.start()]
    instance = 1
    m = _INSTANCE_RE.search(body)
    if m:
        instance = int(m.group(1))
        body = body[: m.start()]
    return body, direction, instance


def _parse_xref_body(body: str) -> tuple[str, Optional[int], Optional[int], Optional[str]]:
    """body starts with 'XR_'. Return (xref_kind, section, page, pin_dotted)."""
    assert body.startswith("XR_")
    rest = body[3:]
    if rest.startswith("same_"):
        rest = rest[5:]
        parts = rest.split("_")
        if len(parts) < 2 or not parts[0].isdigit():
            return ("unresolved", None, None, None)
        page = int(parts[0])
        pin = ".".join(parts[1:])
        return ("same", None, page, pin)
    parts = rest.split("_")
    if len(parts) < 3 or not parts[0].isdigit() or not parts[1].isdigit():
        return ("unresolved", None, None, None)
    section = int(parts[0])
    page = int(parts[1])
    pin = ".".join(parts[2:])
    # Guard against compound terminal-IDs (letter clusters after first 3 fields);
    # handoff §5 pitfall 6: treat as UNKNOWN/unresolved.
    for tok in parts[2:]:
        if not (tok.isdigit() or re.fullmatch(r"\d+[A-Za-z]+\d*", tok)):
            return ("unresolved", section, page, pin)
    return ("cross_section", section, page, pin)


def parse_seed_id(seed_id: str) -> ParsedSeed:
    body, direction, instance = _split_dir_instance(seed_id)
    base_id = body  # by convention base excludes dir + instance

    if body.startswith("XR_"):
        xref_kind, section, page, pin = _parse_xref_body(body)
        kind = "XREF" if xref_kind != "unresolved" else "XREF_UNRESOLVED"
        return ParsedSeed(
            seed_id=seed_id, kind=kind, base_id=base_id,
            direction=direction, instance=instance,
            xref_kind=xref_kind, tgt_section=section,
            tgt_page=page, tgt_pin=pin,
        )

    if body.startswith("T_"):
        return ParsedSeed(seed_id, "TERM", base_id, direction, instance)

    if body == "PE_busbar" or body.startswith("PE_busbar_"):
        return ParsedSeed(seed_id, "PE_BUSBAR", base_id, direction, instance)

    if body.startswith("PEW_"):
        return ParsedSeed(seed_id, "PE_WIRE_LABEL", base_id, direction, instance)

    if body == "PE" or body.startswith("PE_") or body.startswith("PE"):
        # After PE_BUSBAR/PEW_ handled above, remaining PE* are plain PE seeds.
        # Bare 'PE' body, or 'PE' with instance suffix already stripped.
        if body == "PE" or re.fullmatch(r"PE(_\d+)?", body):
            return ParsedSeed(seed_id, "PE", base_id, direction, instance)

    if body.startswith("CT"):
        return ParsedSeed(seed_id, "CT", base_id, direction, instance)

    if body.startswith("PB"):
        return ParsedSeed(seed_id, "PB", base_id, direction, instance)

    # CB phase seeds are emitted as L1/L2/L3 with dir {top,bot}
    if re.fullmatch(r"L\d+", body):
        return ParsedSeed(seed_id, "CB", base_id, direction, instance)
    if body.startswith("CB"):
        return ParsedSeed(seed_id, "CB", base_id, direction, instance)

    return ParsedSeed(seed_id, "UNKNOWN", base_id, direction, instance)
