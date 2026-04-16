"""
Diagnostic pass — DOES NOT mutate anything.

For each paragraph on sheet 101, decides if one of these rules applies,
and if so prints the proposed action. Nothing is written back yet.

Glossary sources (loaded from main repo trace_knowledge.json):
  - 21 system groups: =10, =11, ..., =75
  - 61 locations: +BCS, +BDA, ..., +TSD
  - 6 terminals:  -X10..-X16

Rules under review:
  A. SPLIT_AT_EQUALS
     Paragraph words contain 2+ '=' tokens
     (e.g. '=71/106.2=71/106.2' -> split into two cross-refs)

  B. SPLIT_CROSSREF_TAIL
     Paragraph words start with cross-ref pattern '=XX/YY...' followed
     by more non-cross-ref tokens
     (e.g. '=61/33.3L2-10PM1' -> split into '=61/33.3' + 'L2-10PM1')

  C. FUZZ_LOCATION
     Paragraph contains a '+XXX' token that's NOT in the known location
     set but IS within Levenshtein distance 1 of one that is
     (e.g. '+GOW' -> '+GDW',  '+GGS' -> '+GCS')

  D. FLAG_COMPONENT_LOCATION (flag only, not splitting yet)
     Paragraph starts with '-XXX#' and contains '+XXX' known location
     (e.g. '-SG1+MHI')

  E. GUARD_DIGIT_START (never split)
     Paragraph's first word starts with a digit
     (e.g. '10+E3-X11:1')

  F. SPLIT_DIGIT_GROUPS
     Paragraph's words are ALL pure numbers, and their word-level
     bounding boxes have a spatial gap > threshold between consecutive
     groups. Split the paragraph at each large gap.
     (e.g. '15161718' -> '15' + '16' + '17' + '18')
"""

import json
import re
from pathlib import Path

MAIN_REPO = Path("/Users/josephgorenflo/Documents/traceagentmain")
KNOWLEDGE = MAIN_REPO / "trace_knowledge.json"
SCHEMATIC_JSON = Path("pipeline_500dpi/10_page_1_schematic.json")

# Known component prefixes (user-provided).
# A component label looks like -<PREFIX><digits>[.<digits>]
COMPONENT_PREFIXES = {"CB", "CT", "PM", "FDS", "HTR", "PB", "SG", "W", "X", "Q"}


def load_glossary():
    with open(KNOWLEDGE) as f:
        k = json.load(f)
    sections = set(k.get("system_groups", {}).keys())   # {'=10', '=11', ...}
    locations = set(k.get("locations", {}).keys())      # {'+MHI', '+GDW', ...}
    return sections, locations


def levenshtein(a: str, b: str) -> int:
    """Simple Levenshtein distance."""
    if len(a) < len(b):
        return levenshtein(b, a)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a):
        curr = [i + 1]
        for j, cb in enumerate(b):
            ins = curr[j] + 1
            dele = prev[j + 1] + 1
            sub = prev[j] + (ca != cb)
            curr.append(min(ins, dele, sub))
        prev = curr
    return prev[-1]


def fuzz_location(token: str, locations: set):
    """If token looks like '+XXX' and isn't in locations, find the closest
    known location at edit distance 1. Returns (correction, distance) or None."""
    if not token.startswith("+") or len(token) < 2:
        return None
    if token in locations:
        return None
    best = None
    best_d = 99
    for loc in locations:
        d = levenshtein(token, loc)
        if d < best_d:
            best_d = d
            best = loc
    if best_d <= 1:
        return (best, best_d)
    return None


CROSS_REF_PAT = re.compile(r"^=\d+(?:/[\w.]+)?$")


def count_equals(words):
    return sum(1 for w in words if w == "=")


def starts_with_crossref(words, sections):
    """Does words start with ['=', 'NN', ...] where =NN is a known section?"""
    if len(words) < 2:
        return False
    if words[0] != "=":
        return False
    second = words[1]
    if not second.isdigit():
        return False
    return f"={second}" in sections


def find_crossref_end(words):
    """Given words starting with ['=', 'NN', '/', 'digit.digit'(, extra dot)],
    return index of first word AFTER the cross-ref. Returns None if not cross-ref."""
    if len(words) < 2 or words[0] != "=":
        return None
    # Consume: '=' digits ('/' more-digits-and-dots)
    i = 2  # past '=' and the first digit token
    # Accept an optional slash + digit.digit(.digit)
    if i < len(words) and words[i] == "/":
        i += 1
        if i < len(words) and re.match(r"^\d+(?:\.\d+)*$", words[i]):
            i += 1
    # Accept an optional dash + token (e.g. =61-D50)
    if i < len(words) and words[i] == "-":
        i += 1
        if i < len(words):
            i += 1
    return i


def component_start(words):
    """Paragraph starts with a component label like '-SG1', '-CB1', '-PB1'
    whose prefix is in the known COMPONENT_PREFIXES set."""
    if not words:
        return False
    w = words[0]
    m = re.match(r"^-([A-Z]{1,5})\d+(\.\d+)?$", w)
    if not m:
        return False
    return m.group(1) in COMPONENT_PREFIXES


def digit_start(words):
    return bool(words) and words[0] and words[0][0].isdigit()


def main():
    sections, locations = load_glossary()
    print(f"Glossary: {len(sections)} sections, {len(locations)} locations")
    print()

    with open(SCHEMATIC_JSON) as f:
        data = json.load(f)
    paras = data.get("paragraphs", [])
    print(f"Loaded {len(paras)} paragraphs from {SCHEMATIC_JSON.name}")
    print()

    rule_hits = {
        "A_SPLIT_AT_EQUALS": [],
        "B_SPLIT_CROSSREF_TAIL": [],
        "C_FUZZ_LOCATION": [],
        "D_FLAG_COMPONENT_LOCATION": [],
        "E_GUARD_DIGIT_START": [],
    }

    for idx, p in enumerate(paras):
        words = p.get("words", [])
        text = p["text_nospace"]

        guarded = digit_start(words)
        if guarded:
            rule_hits["E_GUARD_DIGIT_START"].append((idx, p, "guarded"))

        # Rule A: 2+ equals
        if not guarded and count_equals(words) >= 2:
            rule_hits["A_SPLIT_AT_EQUALS"].append((idx, p, words))

        # Rule B: starts with cross-ref AND has trailing words
        if not guarded and starts_with_crossref(words, sections):
            end = find_crossref_end(words)
            if end is not None and end < len(words):
                # Has trailing content after the cross-ref
                rule_hits["B_SPLIT_CROSSREF_TAIL"].append((idx, p, end, words))

        # Rule C: fuzz location corrections
        for w in words:
            fuzz = fuzz_location(w, locations)
            if fuzz:
                rule_hits["C_FUZZ_LOCATION"].append((idx, p, w, fuzz[0], fuzz[1]))

        # Rule D: component + known location (flag only)
        if component_start(words):
            for w in words:
                if w.startswith("+") and w in locations:
                    rule_hits["D_FLAG_COMPONENT_LOCATION"].append((idx, p, w))
                    break

    # Report
    print("=" * 72)
    for rule, hits in rule_hits.items():
        print(f"\n--- {rule} : {len(hits)} paragraph(s) ---")
        if not hits:
            print("   (none)")
            continue
        if rule == "A_SPLIT_AT_EQUALS":
            for idx, p, words in hits:
                print(f"  idx={idx:>3}  ({p['x']},{p['y']})  "
                      f"{p['word_count']}w  {p['text_nospace']!r}")
                print(f"           words={words}")
                # Simulated split: start a new group at each '='
                groups = []
                current = []
                for w in words:
                    if w == "=" and current:
                        groups.append(current)
                        current = []
                    current.append(w)
                if current:
                    groups.append(current)
                for i, g in enumerate(groups):
                    print(f"             -> sub[{i}] {''.join(g)!r}")
        elif rule == "B_SPLIT_CROSSREF_TAIL":
            for idx, p, end, words in hits:
                head = "".join(words[:end])
                tail = "".join(words[end:])
                print(f"  idx={idx:>3}  ({p['x']},{p['y']})  "
                      f"{p['word_count']}w  {p['text_nospace']!r}")
                print(f"             -> cross_ref={head!r}  tail={tail!r}")
        elif rule == "C_FUZZ_LOCATION":
            for idx, p, orig, fix, dist in hits:
                print(f"  idx={idx:>3}  ({p['x']},{p['y']})  "
                      f"{p['text_nospace']!r}")
                print(f"             -> correct {orig!r} to {fix!r}  (dist={dist})")
        elif rule == "D_FLAG_COMPONENT_LOCATION":
            for idx, p, loc in hits:
                print(f"  idx={idx:>3}  ({p['x']},{p['y']})  "
                      f"{p['text_nospace']!r}   contains known location {loc!r}")
        elif rule == "E_GUARD_DIGIT_START":
            for idx, p, _ in hits:
                print(f"  idx={idx:>3}  ({p['x']},{p['y']})  "
                      f"{p['text_nospace']!r}   words={p['words']}")

    print()
    print("=" * 72)
    print("Summary:")
    for rule, hits in rule_hits.items():
        print(f"  {rule:<30} {len(hits):>3}")


if __name__ == "__main__":
    main()
