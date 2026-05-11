"""
Paragraph Filter — splits Google Vision paragraphs into tight sub-paragraphs
using the word-level glyph detections for pixel-accurate bounding boxes.

Uses BOTH datasets from the same Google Vision call:
  - paragraphs[]   logical groupings (fullTextAnnotation)
  - detections[]   pixel-accurate word glyph boxes (textAnnotations)

Split rules applied in order:

  Rule A  SPLIT_AT_EQUALS
    Any '=' with content before it starts a new sub-paragraph.
    Handles doubled cross-refs ('=71/106.2=71/106.2'), wire-label to
    cross-ref boundaries ('10HTR1PE=41/109.4'), and any other mid-
    paragraph '=' occurrence.

  Rule B  SPLIT_CROSSREF_TAIL
    Paragraph starts with '=<known-section>/<digits>(.<digits>)?' and
    has words after the cross-ref pattern — split into [cross-ref] +
    [tail]  (e.g. '=61/33.3L2-10PM1' -> '=61/33.3' + 'L2-10PM1').

  Rule G  SPLIT_DECIMAL_TAIL
    Cross-ref format is =XX/YY[.x][.x] where YY is 1+ digits and each
    optional decimal segment is exactly ONE digit. Up to TWO '.x'
    segments are allowed (amended schematics legitimately use YY.Z.W
    addresses). Anything past that is tail and gets split.
    Valid:    4.1, 4.1.2, 33.3, 106.2
    Split:    4.1.2.3 -> 4.1.2 + .3
              4.22    -> 4.2 + 2
              4.22.2  -> 4.2 + 2.2
    The multi-decimal token is a single glyph from Google Vision;
    its bbox is split proportionally by character count.

  Rule F  SPLIT_DIGIT_GROUPS
    If every word is a pure integer and the measured gap between
    consecutive glyphs along the reading axis exceeds the threshold,
    split at that gap. Data-measured threshold of 50 px at 500 DPI.

  Rule H  SPLIT_WIRELABEL_CROSSREF
    Paragraph contains a '/' followed by a sheet-like cross-ref
    number (\d+\.\d+) and has content before the '/'.  Splits the
    wire label from the trailing cross-ref so each becomes its own
    anchor.  Works for two token shapes:
      ['Q1', ':', '2', '/', '101.5']    -> ['Q1', ':', '2'] + ['/', '101.5']
      ['-Q1', ':', 'PE', '/101.4']       -> ['-Q1', ':', 'PE'] + ['/101.4']
    Guards: does not fire on paragraphs starting with '=' (those are
    cross-refs handled by rules A/B), and requires the tail to match
    the sheet cross-ref format.

  Rule K  SPLIT_PIN_ROW
    Google Vision sometimes glues a row of horizontally-adjacent
    vertical-pin labels (L1, L2, L3 at the top of a device) into a
    single horizontal paragraph: text_nospace = 'L1L2L3' with
    words=['L1', 'L2', 'L3'].  Downstream regex matches on
    individual labels then fail.

    If a paragraph contains 2+ words AND every word individually
    matches a known terminal-label or cross-ref pattern, split each
    word into its own paragraph using its own glyph bbox.  Conservative
    by construction: any word that doesn't match a pattern blocks the
    rule from firing, so 'AWG L1' or '4160V' won't be split.

    Also subsumes the simple cases Rule F handles ('15161718' is also
    an all-digit row); Rule K runs first since it covers letter-prefix
    pin rows that Rule F can't.

  Rule O  SPLIT_DEVICE_CABINET_MODIFIER
    Google Vision sometimes glues a 2-line stacked label into one
    paragraph: a device label on top of its cabinet/section modifier
    ('-CONT10' over '+E13' becomes one paragraph '-CONT10+E13' with
    bbox height ~87 px = 2x normal line height).

    Restricted to the 5 device families that have line-tracer
    templates today:  PB, CB, MSP, CONT, DBK
    (with mixed-case OCR variants like '-DBk1' also matched).

    When a paragraph's text matches DEVICE_CABINET_GLUE_RE AND its
    height exceeds 60 px (the 2-line glue signature), split into two
    paragraphs at the bbox y-midpoint:
      - top half (low y) gets the device label '-XXNN' / '-XXNNA'
      - bottom half (high y) gets the cabinet modifier '+XNN'

    Documented cases:
      sheet 11/8 : -CONT10/22/24 + E13
      sheet 11/10: -DBK1, -DBK3 + E20

    NOT covered (no template yet): X (terminal blocks), W (wire refs),
    S (selector switches), CBB, etc.  Add to DEVICE_FAMILIES when a
    new template family ships.

    See OCR_CONT_LABEL_GLUE.md and OCR_DEVICE_CABINET_GLUE_GENERALIZE.md
    for context.

  Rule J  SPLIT_GLUED_XREF_DASH
    Single-token paragraphs matching '/NN.N-<rest>' where Google Vision
    read whitespace between a slash cross-ref and an adjacent wire
    label as a dash, gluing them into one token.  On Noell drawings
    a legit '/NN.N' never has a dash-suffix, so any '-' immediately
    after '/NN.N' is always spurious.  Splits at that dash.
    Example: '/102.8-10-120V:6' -> '/102.8' + '10-120V:6'
    Since the original is one glyph, the sub-bboxes come from a
    proportional character-count split (same technique as Rule G).

  Rule M  SYNTHESIZE_MOTOR_ROW_SIBLINGS
    Google Vision occasionally drops some motor-terminal labels even
    when they're visually present (sheet 102 misses 1U, 1V, 4V, 4W
    despite detecting 1W and 4U).  Rule M fills the gaps using the
    geometric regularity of motor-terminal triplets:

      Motor pins always come in U/V/W triplets, ~230 px apart at
      500 DPI on Noell drawings.  If a 'motor instance' (paragraphs
      sharing the same digit prefix and y-row) is missing one or
      two of U/V/W, predict the missing positions from detected
      siblings' spacing.

    Algorithm:
      1. Find all '^[1-9][UVWuvw]$' paragraphs.
      2. Group by (digit, y±15px) -> motor instance.
      3. For instances with 2+ siblings, derive local spacing.
      4. Compute sheet-wide median spacing from all 2+-sibling rows.
      5. For instances with <3 siblings, synthesize the missing ones
         using local spacing (preferred) or sheet-wide median.
      6. Synthesized paragraphs get synthesized=True, rule='M',
         and origin_idx=-1.

    Skipped if no row on the sheet has 2+ siblings (no spacing to
    derive).  Case (upper/lower) of synthesized siblings follows
    majority of detected siblings in the same instance.

  Rule P  CORRECT_LEADING_1_AS_SLASH
    Google sometimes reads a slash glyph as digit '1' on small/dense
    labels. A token like '18.8' (1 + digit + . + digit) at a position
    where a slash cross-ref makes sense is almost certainly the
    misread of '/8.8'. Rule P replaces the leading '1' with '/' for
    tokens matching the narrow pattern '^1\\d\\.\\d$'. Examples:
      '18.8' -> '/8.8'   (sheet 11/10 upper-left case)
      '17.5' -> '/7.5'
      '14.2' -> '/4.2'
    Conservative — matches only single-digit-then-decimal-then-single-
    digit. Broader '1\\d+\\.\\d+' shapes are left alone (legitimate
    measurements like '120.5' might be real values).

  Rule Q  SYNTHESIZE_PHASE_PIN_SIBLINGS
    Mirror of Rule M for phase-pin labels (L1/L2/L3, V1/V2/V3) on
    3-phase device pin rows.  Same OCR-coverage gap that motor
    triplets hit — when 2 of 3 phase pins are detected on a device's
    pin row, synthesize the missing 3rd from the spacing of the
    two detected siblings.

    Documented case: sheet 11/7 -DBK1 top row has L2 + L3 detected,
    L1 missing.  After Rule Q the top row has all 3, the line
    tracer's shared-row guard activates, horizontal seeds blocked.

    Three guards prevent the most common false-positive class
    (two unrelated same-row L-pins on different devices):

      (a) DISTINCT DIGITS — two pins with the same digit (['L2','L2'])
          mean two separate devices, not a partial triplet.  Skip.
      (b) SPACING SANITY  — adjacent phase pins are ~100-200 px apart
          at 500 DPI.  Reject pairs whose per-digit spacing exceeds
          PHASE_PIN_MAX_SPACING_PX (default 300).
      (c) ON-PAGE CHECK   — projected x for the missing sibling must
          be inside [0, sheet_width].

    Since the proximity-to-device-anchor guard from the design doc
    would require loading device anchors, we start with the simpler
    spacing guard.  If regression catches false positives on golden
    sheets, add proximity check on top.

  Rule R  SPLIT_PHASE_PIN_PREFIX
    Google Vision sometimes glues a phase-pin label (L1/L2/L3 or
    V1/V2/V3) to an adjacent label that happens to share its y-row.
    Sheet 11/10 -DBK3 bottom row: 'L3 PE - busbar' arrives as one
    paragraph with words=['L3','PE','-','busbar'].  Without splitting,
    the L3 anchor is invisible to the shared-row guard and Rule Q
    can't complete the row.

    Fires when:
      - words[0] matches ^[LV][1-3]$ pre-fuzz, AND
      - words[1] is glyph-wise to the right of words[0], AND
      - the glyph gap between words[0] and words[1] >= 30 px.

    Pre-fuzz match protects compound labels like 'LZ-SPARE-HVR-GCS'
    (10/101) where the OCR returns 'LZ' (corrected to L2 only later
    by Rule C).  Glyph-gap threshold separates whitespace-spaced
    tokens (51-66 px gaps observed) from hyphen-joined compounds
    (3-11 px gaps observed).

    After Rule R the bottom row of -DBK3 has L2 + L3 detected,
    Rule Q completes the row by synthesizing L1, the shared-row
    guard activates, and the line tracer no longer emits stray
    horizontal seeds along the device's bottom edge.

  Rule N  STRIP_LEADING_I
    Google reads a thin vertical wire stroke immediately to the left
    of a label as the letter 'I' and prepends it to the label text.
    Always strip — never invent a '1' in place of the I (we don't
    fabricate characters).  Examples:
      'IX1' -> 'X1'    (wire stroke artifact)
      'IPE' -> 'PE'    (wire stroke artifact)
      'IGN' -> 'GN'    (wire stroke artifact)
    Applied only when the stripped version matches a known label
    pattern, so random tokens like 'IN' or 'IS' are left alone.

  Rule L  STRIP_LEADING_NOISE_DOT
    Google occasionally prepends a stray '.' to a slash cross-ref:
    './4.2' instead of '/4.2'.  On Noell drawings this leading '.'
    is always OCR noise (decimals never lead a label, only follow
    digits).  Rule L strips the leading '.' from any paragraph
    whose text starts with './' followed by a valid sheet cross-ref
    (\d+\.\d+).  Handles all three word-shape variants Google
    produces: ['./4.2'], ['.', '/4.2'], or ['.', '/', '4.2'].
    Bbox is unchanged (still spans the area where the dropped dot
    was — wire tracer will anchor slightly off-center but in the
    correct neighborhood).

  Rule S  FUZZ_SINGLE_CHAR_MISREAD
    Two single-character OCR misreads that Google Vision produces on
    terminal-numbering rows:
      '&' -> '8'   (digit 8 read as ampersand)
      '0' -> '9'   (digit 9 read as zero) — gated
    Documented case: sheet 10/103 FAN CONTROLLER terminal row at
    cy~918, where terminals 8 and 9 fail to OCR as digits.

    The '&' correction is unconditional (only one bare '&' in the
    whole corpus, the FAN CONTROLLER 8 itself).  The '0' correction
    fires only when a same-row neighbor (within 150 px x, ±10 px y)
    is a bare '8'/'just-corrected &'.  Without the guard, sheet
    10/102 cy~2946 (a row of 21 bare '0' tokens — a legitimate
    '0 AWG' wire-spec annotation) would be clobbered to '9 AWG'.

    Runs after Rule C so any '8' produced by Rule C fuzz correction
    counts as a guard token for the '0' check.

  Rule C  FUZZ_CORRECT_OCR_ERRORS
    After splitting, correct single-character OCR errors against
    known label sets (phases, voltage inputs, locations). A token
    not in the known set but at Levenshtein distance 1 from exactly
    one known member gets corrected to that member.
    Handles common Google Vision confusions: 2<->Z, O<->D, G<->C.
    Examples:
      'VZ'   -> 'V2'     (V2 voltage input)
      'LZ'   -> 'L2'     (phase label)
      '+GOW' -> '+GDW'   (gantry drive waterside)
      '+GGS' -> '+GCS'   (ground control station)
    Conservative: only corrects when exactly one candidate matches at
    distance 1, so we never invent. Bounding box is unchanged.

Priority: '=' wins over '/'. We do not split at '/' yet — no cases
on sheet 101 benefit and common specs ('4160V3PHASE/60Hz') would be
wrongly split.
"""

import json
import re
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple


# Known label sets for Rule C.  Extended by the glossary at runtime.
# Phase labels on bus bars / wires.
KNOWN_PHASES = {"L1", "L2", "L3", "PE", "N"}
# Voltage inputs on power monitors (PM*, PMx).
KNOWN_VOLTAGE_INPUTS = {"V1", "V2", "V3"}
# Wire color codes.
KNOWN_COLORS = {"BK", "RD", "GN", "BL", "YE", "OR", "VI", "GR", "WH", "BN"}

# Motor terminal labels — 3-phase windings indexed 1-9.  Both cases are
# preserved separately (no normalization) so 'Zu' -> '2u' and 'ZW' ->
# '2W' both correct via Levenshtein-1 + Z<->2 confusion tiebreaker
# without changing the case the OCR returned.
KNOWN_MOTOR_TERMINALS = {
    f"{n}{c}"
    for n in "123456789"
    for c in "UVW"
} | {
    f"{n}{c}"
    for n in "123456789"
    for c in "uvw"
}


def levenshtein(a: str, b: str) -> int:
    """Iterative Levenshtein distance — O(len(a)*len(b))."""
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


# Known Google Vision character-shape confusions observed on these
# schematics.  Stored as frozensets so lookup is symmetric.
OCR_CONFUSION_PAIRS = frozenset(
    frozenset(p) for p in [
        ("2", "Z"),   # 'V2' read as 'VZ', 'L2' read as 'LZ'
        ("O", "D"),   # '+GDW' read as '+GOW'
        ("G", "C"),   # '+GCS' read as '+GGS'
        ("0", "O"),   # zero vs letter O
        ("1", "I"),   # one vs I
        ("1", "l"),   # one vs lowercase l
        ("5", "S"),   # five vs S
        ("8", "B"),   # eight vs B
        ("6", "G"),   # six vs G
    ]
)


def _one_char_diff(a: str, b: str) -> Optional[Tuple[str, str]]:
    """If `a` and `b` are equal length with exactly one substitution,
    return (char_from_a, char_from_b). Otherwise None."""
    if len(a) != len(b):
        return None
    diffs = [(ca, cb) for ca, cb in zip(a, b) if ca != cb]
    if len(diffs) == 1:
        return diffs[0]
    return None


def fuzz_correct(token: str, known: Set[str]) -> Optional[str]:
    """Return the canonical form of `token` from `known` if it is at
    Levenshtein distance 1 from a unique member. Otherwise None.

    Conservative in two layers:
      1. Token must be at distance 1 from at least one known member.
      2. If multiple candidates are at distance 1, apply a tiebreaker:
         keep only candidates whose single substituted char is a
         known Google Vision OCR confusion (Z<->2, O<->D, G<->C, etc.).
         If exactly one candidate survives the tiebreaker, return it.
      3. Already-matching tokens return None.
    """
    if token in known:
        return None
    if len(token) < 2:
        return None

    candidates = [k for k in known if levenshtein(token, k) == 1]
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]

    # Multiple candidates — prefer those using a known confusion pair.
    preferred = []
    for cand in candidates:
        diff = _one_char_diff(token, cand)
        if diff is not None and frozenset(diff) in OCR_CONFUSION_PAIRS:
            preferred.append(cand)

    if len(preferred) == 1:
        return preferred[0]
    return None


# Default data-driven threshold — measured on sheet 101 all-digit
# paragraphs (real gaps 67-79 px) with safe buffer of 17 px.
DEFAULT_DIGIT_GAP_THRESHOLD_PX = 50


def load_glossary(knowledge_path: str) -> Tuple[Set[str], Set[str]]:
    """Load section and location sets from trace_knowledge.json."""
    with open(knowledge_path) as f:
        k = json.load(f)
    sections = set(k.get("system_groups", {}).keys())
    locations = set(k.get("locations", {}).keys())
    return sections, locations


def words_inside_paragraph(detections: List[Dict], para: Dict) -> List[Dict]:
    """Return word-level detections whose center lies inside the paragraph bbox."""
    x1, y1 = para["x"], para["y"]
    x2, y2 = x1 + para["width"], y1 + para["height"]
    out = []
    for d in detections:
        cx = d["x"] + d["width"] // 2
        cy = d["y"] + d["height"] // 2
        if x1 <= cx <= x2 and y1 <= cy <= y2:
            out.append(d)
    return out


def compute_sub_bbox(glyphs: List[Dict]) -> Optional[Tuple[int, int, int, int]]:
    """Tight bbox covering a list of glyph detections. Returns (x, y, w, h)."""
    if not glyphs:
        return None
    x1 = min(g["x"] for g in glyphs)
    y1 = min(g["y"] for g in glyphs)
    x2 = max(g["x"] + g["width"] for g in glyphs)
    y2 = max(g["y"] + g["height"] for g in glyphs)
    return x1, y1, x2 - x1, y2 - y1


def match_words_to_groups(groups: List[List[str]], candidates: List[Dict]
                          ) -> List[List[Dict]]:
    """Assign candidate glyphs to their respective group by text match in
    reading order. Returns a list of glyph lists, one per group."""
    flat_words = [w for g in groups for w in g]
    candidates = list(candidates)
    matched = []
    idx = 0
    for w in flat_words:
        found = None
        for i in range(idx, len(candidates)):
            if candidates[i]["text"] == w:
                found = i
                break
        if found is None:
            for i in range(len(candidates)):
                if candidates[i]["text"] == w:
                    found = i
                    break
        if found is None:
            matched.append(None)
        else:
            matched.append(candidates.pop(found))
            idx = 0

    out = []
    i = 0
    for g in groups:
        group_glyphs = matched[i:i + len(g)]
        out.append([m for m in group_glyphs if m is not None])
        i += len(g)
    return out


def find_crossref_end(words: List[str], sections: Set[str]) -> Optional[int]:
    """Index of first word after a leading =<section>/<digits>(.<digits>)?
    cross-ref pattern, or None if the words don't start with one.

    Two accepted shapes after the section:
      - '/<digits>'           (dense cross-ref, e.g. =11/1.3)
      - '-<tag>'              (variant cross-ref, e.g. =61-D50)

    Bare '=<section>+<anything>' (section+location compound) or
    '=<section>' alone is NOT a cross-ref — returns None so Rule B
    does not wrongly split these apart.
    """
    if len(words) < 2 or words[0] != "=":
        return None
    if not words[1].isdigit() or f"={words[1]}" not in sections:
        return None
    i = 2
    # Shape 1: '/' + clean digits (+ optional '.digits').  If the
    # tail word contains cruft (trailing dash, glued label, etc.),
    # return None so Rule G gets to handle it instead — Rule G can
    # walk character-by-character and split '7.10-' into '7.1' + '0-'.
    if i < len(words) and words[i] == "/":
        i += 1
        if i < len(words) and re.match(r"^\d+(?:\.\d+)*$", words[i]):
            return i + 1
        # '/' present but tail word isn't clean digits — let Rule G try.
        return None
    # Shape 2: '-' + tag (e.g. '=61-D50')
    if i < len(words) and words[i] == "-":
        if i + 1 < len(words):
            return i + 2
    # Neither shape matched — not a cross-ref start
    return None


def split_by_rules(words: List[str], sections: Set[str]
                   ) -> Tuple[List[List[str]], Optional[str]]:
    """Apply Rules A and B to a word list. Returns (groups, rule_name)."""
    # Rule A: split at any '=' with content before it
    groups_a = []
    current = []
    for w in words:
        if w == "=" and current:
            groups_a.append(current)
            current = []
        current.append(w)
    if current:
        groups_a.append(current)
    if len(groups_a) > 1:
        return groups_a, "A"

    # Rule B: starts with cross-ref, has trailing words
    end = find_crossref_end(words, sections)
    if end is not None and end < len(words):
        return [words[:end], words[end:]], "B"

    return [words], None


def split_decimal_tail(para: Dict, detections: List[Dict],
                       sections: Set[str]) -> Tuple[
                           Optional[List[List[str]]], Optional[List[List[Dict]]]]:
    """Rule G: split =<section>/<token> when <token> exceeds YY[.x][.x]
    format. Returns (groups, per_group_glyphs) or (None, None)."""
    words = para.get("words", [])
    if len(words) != 4:
        return None, None
    if words[0] != "=":
        return None, None
    if not words[1].isdigit() or f"={words[1]}" not in sections:
        return None, None
    if words[2] != "/":
        return None, None

    last = words[3]
    # Walk: YY (leading digits), then up to 2 '.singledigit' segments
    i = 0
    while i < len(last) and last[i].isdigit():
        i += 1
    if i == 0:
        return None, None
    for _ in range(2):
        if i + 1 < len(last) and last[i] == "." and last[i + 1].isdigit():
            i += 2
        else:
            break
    if i >= len(last):
        return None, None  # No tail — valid cross-ref as-is

    head_text = last[:i]
    tail_text = last[i:]

    # Find the glyph that matches `last`
    candidates = words_inside_paragraph(detections, para)
    last_glyph = None
    for g in candidates:
        if g["text"] == last:
            last_glyph = g
            break
    if last_glyph is None:
        return None, None

    # Split the single glyph bbox proportionally by character count
    total_chars = len(last)
    head_chars = len(head_text)
    orientation = "vertical" if para["height"] > para["width"] * 2 else "horizontal"

    if orientation == "vertical":
        total_h = last_glyph["height"]
        head_h = total_h * head_chars // total_chars
        tail_h = total_h - head_h
        # Bottom-to-top reading: head at bottom (higher y), tail at top
        head_glyph = {"text": head_text, "x": last_glyph["x"],
                      "y": last_glyph["y"] + tail_h,
                      "width": last_glyph["width"], "height": head_h}
        tail_glyph = {"text": tail_text, "x": last_glyph["x"],
                      "y": last_glyph["y"],
                      "width": last_glyph["width"], "height": tail_h}
    else:
        total_w = last_glyph["width"]
        head_w = total_w * head_chars // total_chars
        tail_w = total_w - head_w
        head_glyph = {"text": head_text, "x": last_glyph["x"],
                      "y": last_glyph["y"], "width": head_w,
                      "height": last_glyph["height"]}
        tail_glyph = {"text": tail_text, "x": last_glyph["x"] + head_w,
                      "y": last_glyph["y"], "width": tail_w,
                      "height": last_glyph["height"]}

    other_glyphs = [g for g in candidates if g is not last_glyph]
    if orientation == "vertical":
        other_glyphs.sort(key=lambda g: -g["y"])
    else:
        other_glyphs.sort(key=lambda g: g["x"])

    return (
        [words[:3] + [head_text], [tail_text]],
        [other_glyphs + [head_glyph], [tail_glyph]],
    )


SHEET_REF_TAIL_RE = re.compile(r"^\d+\.\d+$")
SLASH_CROSSREF_TOKEN_RE = re.compile(r"^/\d+\.\d+$")

# Rule O: 2-line stacked label glue (e.g. '-CONT10' over '+E13'
# becomes '-CONT10+E13' as one paragraph).  Restricted to the device
# families that have line-tracer templates today: PB, CB, MSP, CONT,
# DBK.  Wire-label / terminal / switch families (X, W, S, CBB, ...)
# intentionally NOT covered — they don't have templates yet, and
# splitting their cabinet modifier off would change downstream behavior
# we haven't validated.  Add new families to DEVICE_FAMILIES when
# their template lands.
#
# Family prefix accepts mixed case ('-DBk1' is a known OCR variant of
# '-DBK1') but the cabinet modifier stays uppercase since '+E13' is
# the glossary canonical form.  The bbox height guard (>60 px) ensures
# this is a 2-line glue rather than a single-line token that happens
# to share the same shape.
DEVICE_FAMILIES = ("PB", "CB", "MSP", "CONT", "DBK")
_FAMILY_ALT = "|".join(
    "".join(f"[{c}{c.lower()}]" for c in fam) for fam in DEVICE_FAMILIES
)
# Cabinet modifier accepts 1+ uppercase letters followed by 1+ digits.
# Covers '+E13', '+E20' (1 letter) and '+TEC1', '+OPC1' (multi-letter
# location prefixes from the glossary).  Cabinet stays uppercase since
# '+E13' / '+TEC1' are the glossary canonical forms.
DEVICE_CABINET_GLUE_RE = re.compile(
    rf"^(-(?:{_FAMILY_ALT})\d+[A-Za-z]?)(\+[A-Z]+\d+)$"
)
DEVICE_2LINE_HEIGHT_PX = 60


# Rule J: single glued token of shape '/NN.N-<anything>'.
# Captures the slash cross-ref prefix and the trailing content (the
# dash itself is dropped — it's OCR noise inserted where whitespace
# was).
GLUED_XREF_DASH_RE = re.compile(r"^(/\d+\.\d+)-(.+)$")

# Rule L: leading-dot OCR noise on slash cross-refs.  Matches the
# whole text (with or without a leading '.', possibly with the dot
# glued to '/' or sitting as its own word).
LEADING_DOT_XREF_RE = re.compile(r"^\.(/\d+\.\d+)$")


# Rule K: terminal-label / xref patterns.  A paragraph whose every
# word matches one of these is a row of physically separate labels
# that Google glued into one paragraph.  Order doesn't matter;
# we check for any match.
_PIN_ROW_PATTERNS = [
    re.compile(r"^\d{1,3}$"),                  # pure digit terminal: 1, 15, 120
    re.compile(r"^[A-Z]\d{1,2}$"),             # letter+digit pin: L1, V3, Q9
    re.compile(r"^/\d+\.\d+$"),                # slash xref: /101.4
    re.compile(r"^=\d+/\d+(?:\.\d+){1,2}$"),   # full xref: =11/1.3, =11/1.3.4
    re.compile(r"^\d+[A-Z]\d+\.\d+$"),         # wire address: 01L2.2
    re.compile(r"^\d+\.\d+$"),                 # bare decimal: 102.3, 113.4
]


def _is_pin_label(token: str) -> bool:
    """True if `token` is a single terminal label, xref, or wire
    address — anything that looks like a discrete on-drawing label."""
    return any(p.match(token) for p in _PIN_ROW_PATTERNS)


# Text-kind classification — emitted per paragraph so downstream
# consumers (search-db, wire-tracer, annotator) can filter without
# re-parsing the text.  Categories requested by search-db:
#   wire_tag | xref | component_id | note | other

# xref: full cross-reference '=XX/NN.N' (with optional '-tag' or
# multi-decimal amendments) OR bare slash cross-ref '/NN.N'.
_XREF_RE = re.compile(
    r"^(?:=\d+(?:/[\d.]+|\-[A-Z0-9]+)?|/\d+\.\d+(?:-\w*)?)$"
)

# wire_tag: has a colon-separated terminal suffix (':15', ':PE', etc.)
# Mirrors the regex sketch in the search-db hand-off, but allows either
# '-' or '+' after a leading digit prefix so '10+E3-X11:1' is a wire_tag.
_WIRE_TAG_RE = re.compile(
    r"^(?:\d+[-+])?-?[A-Z][A-Z0-9]*"
    r"(?:-[A-Z0-9.]+)*"
    r"(?:\+[A-Z0-9]+)?"
    r":\w+$"
)

# component_id: starts with '-' + letter + digit (optional location
# suffix '+XXX' or trailing '-tag').  Covers -CB1, -SG1+MHI,
# -W1944.1, -SG1L2-PTM1+GCS.
_COMPONENT_ID_RE = re.compile(
    r"^-[A-Z][A-Z0-9]*\d+(?:\.\d+)*"
    r"(?:-[A-Z0-9]+)*"
    r"(?:\+[A-Z0-9]+)?$"
)


def classify_text_kind(text: str) -> str:
    """Return one of 'wire_tag', 'xref', 'component_id', 'note', 'other'.

    Strips any leading '*' (Excel escape) before classifying.
    """
    if not text:
        return "other"
    t = text[1:] if text.startswith("*") else text

    if _XREF_RE.match(t):
        return "xref"
    if _WIRE_TAG_RE.match(t):
        return "wire_tag"
    if _COMPONENT_ID_RE.match(t):
        return "component_id"
    # Note: anything with at least one letter and length >= 2 that
    # wasn't matched above.  Covers MAIN, HOUSE, PE, L1, BK, 120V,
    # 3x12AWG, etc.
    if len(t) >= 2 and any(c.isalpha() for c in t):
        return "note"
    return "other"


def split_wirelabel_crossref(para: Dict, detections: List[Dict]
                             ) -> Tuple[Optional[List[List[str]]],
                                        Optional[List[List[Dict]]]]:
    """Rule H: split a wire label glued to a sheet cross-ref.

    Covers the '<wire label> / <sheet>.<area>' pattern where the '/'
    may appear as its own token or be glued to the digits:
        ['Q1', ':', '2', '/', '101.5']     -> 'Q1:2'   + '/101.5'
        ['-Q1', ':', 'PE', '/101.4']        -> '-Q1:PE' + '/101.4'

    Guards:
      - Paragraph must not start with '=' (those are cross-refs
        handled by Rules A/B).
      - Tail after '/' must match the sheet cross-ref format
        (digits.digits), so specs like '4160V3PHASE/60Hz' and
        '3/0AWG' stay intact.
      - Head must be non-empty (standalone '/101.5' is not split).

    Returns (groups, per_group_glyphs=None). Caller performs the
    standard word-to-glyph match to build tight sub-bboxes.
    """
    words = para.get("words", [])
    if len(words) < 2:
        return None, None
    if words[0] == "=":
        return None, None

    split_idx = None
    for i, w in enumerate(words):
        if i == 0:
            continue
        if w == "/" and i + 1 < len(words):
            if SHEET_REF_TAIL_RE.match(words[i + 1]):
                split_idx = i
                break
        if SLASH_CROSSREF_TOKEN_RE.match(w):
            split_idx = i
            break

    if split_idx is None or split_idx == 0:
        return None, None

    head_words = words[:split_idx]
    tail_words = words[split_idx:]
    if not head_words:
        return None, None

    # Return None for per_group_glyphs — the caller will run standard
    # word-to-glyph matching against the detections inside the
    # paragraph bbox.  Both glyph shapes are handled cleanly there:
    # '/' as its own glyph, or '/101.5' as one glyph.
    return [head_words, tail_words], None


def split_device_cabinet_modifier(para: Dict, detections: List[Dict]
                                  ) -> Tuple[Optional[List[List[str]]],
                                             Optional[List[List[Dict]]]]:
    """Rule O: split a 2-line stacked device-cabinet label that Google
    Vision merged into one paragraph.

    Target shape:
      text_nospace matches DEVICE_CABINET_GLUE_RE AND bbox height > 60.

    Family-agnostic regex catches CONT, DBK, S, MSP, CB, CT, etc.
    Family prefix accepts mixed case ('-DBk1' OCR variant of '-DBK1').

    The original is one OCR token covering two stacked lines.  Since
    we don't have separate glyph data for the two halves, the
    sub-bboxes are derived by splitting the parent bbox at the
    y-midpoint:
      head (top line, low y)    : '-CONTNN', y = parent.y, height = h/2
      tail (bottom line, high y): '+ENN',    y = parent.y + h/2, height = h/2

    Returns (groups, per_group_glyphs) or (None, None).  The
    per_group_glyphs list contains synthetic glyph dicts so the
    standard sub-paragraph builder treats them as tight bboxes.
    """
    text = para.get("text_nospace") or ""
    if text.startswith("*"):
        text = text[1:]
    m = DEVICE_CABINET_GLUE_RE.match(text)
    if not m:
        return None, None
    if para.get("height", 0) <= DEVICE_2LINE_HEIGHT_PX:
        return None, None

    head_text = m.group(1)
    tail_text = m.group(2)
    half_h = para["height"] // 2
    px = para["x"]
    py = para["y"]
    pw = para["width"]

    head_glyph = {
        "text": head_text,
        "x": px,
        "y": py,
        "width": pw,
        "height": half_h,
    }
    tail_glyph = {
        "text": tail_text,
        "x": px,
        "y": py + half_h,
        "width": pw,
        "height": para["height"] - half_h,
    }

    return [[head_text], [tail_text]], [[head_glyph], [tail_glyph]]


def split_glued_crossref_dash(para: Dict, detections: List[Dict]
                              ) -> Tuple[Optional[List[List[str]]],
                                         Optional[List[List[Dict]]]]:
    """Rule J: split a single-token paragraph where Google glued a
    slash cross-ref to an adjacent wire label via a spurious dash.

    Target shape: '/NN.N-<anything>'  (exactly one word, matches
    GLUED_XREF_DASH_RE).  Produces:
       head = '/NN.N'
       tail = everything after the dash (dash dropped)

    Since the token is one glyph from Google, the sub-bboxes come
    from a proportional character-count split — same technique as
    Rule G.  Returns (groups, per_group_glyphs) or (None, None).
    """
    words = para.get("words", [])
    if len(words) != 1:
        return None, None
    token = words[0]
    m = GLUED_XREF_DASH_RE.match(token)
    if not m:
        return None, None

    head_text = m.group(1)
    tail_text = m.group(2)

    # Find the glyph detection — should be the only one inside this
    # paragraph's bbox with matching text.
    candidates = words_inside_paragraph(detections, para)
    glyph = None
    for g in candidates:
        if g["text"] == token:
            glyph = g
            break
    if glyph is None:
        return None, None

    # Proportional character-count split.  The dropped '-' accounts
    # for one character of the original token.
    head_chars = len(head_text)
    tail_chars = len(tail_text)
    total_chars = len(token)  # head + 1 (dash) + tail

    orientation = "vertical" if para["height"] > para["width"] * 2 else "horizontal"
    if orientation == "horizontal":
        total_w = glyph["width"]
        head_w = total_w * head_chars // total_chars
        tail_w = total_w * tail_chars // total_chars
        dash_w = total_w - head_w - tail_w  # width of the dropped dash
        head_glyph = {
            "text": head_text,
            "x": glyph["x"],
            "y": glyph["y"],
            "width": head_w,
            "height": glyph["height"],
        }
        tail_glyph = {
            "text": tail_text,
            "x": glyph["x"] + head_w + dash_w,
            "y": glyph["y"],
            "width": tail_w,
            "height": glyph["height"],
        }
    else:
        # Vertical: reading bottom-to-top, head is at the bottom
        # (higher y) and tail is at the top (lower y).
        total_h = glyph["height"]
        head_h = total_h * head_chars // total_chars
        tail_h = total_h * tail_chars // total_chars
        dash_h = total_h - head_h - tail_h
        head_glyph = {
            "text": head_text,
            "x": glyph["x"],
            "y": glyph["y"] + tail_h + dash_h,
            "width": glyph["width"],
            "height": head_h,
        }
        tail_glyph = {
            "text": tail_text,
            "x": glyph["x"],
            "y": glyph["y"],
            "width": glyph["width"],
            "height": tail_h,
        }

    return [[head_text], [tail_text]], [[head_glyph], [tail_glyph]]


def split_pin_row(para: Dict, detections: List[Dict]
                  ) -> Tuple[Optional[List[List[str]]],
                             Optional[List[List[Dict]]]]:
    """Rule K: split a paragraph whose words are all terminal-label
    or cross-ref patterns into one paragraph per word.

    Triggered when:
      - paragraph has >=2 words, AND
      - every word individually matches one of the patterns in
        _PIN_ROW_PATTERNS (digit, letter+digit, /N.N, =XX/N.N, etc.)

    Returns (groups, per_group_glyphs) or (None, None).  Word-to-glyph
    matching is deferred to the standard apply_filter glyph-match
    pass, which produces tight per-word bboxes from the detections
    inside the original paragraph's bbox.
    """
    words = para.get("words", [])
    if len(words) < 2:
        return None, None
    if not all(_is_pin_label(w) for w in words):
        return None, None
    groups = [[w] for w in words]
    return groups, None  # signal: use standard match_words_to_groups


# Rule R: phase-pin prefix split.  Minimum horizontal gap (in raw OCR
# pixels) between the phase-pin glyph and the following word's glyph
# for the split to fire.  Tight gaps (<30 px) indicate a hyphen-joined
# compound label (e.g. 'L2-SPARE-HVR-GCS') and must NOT split; wide
# gaps (>=30 px) indicate whitespace separation between distinct
# tokens (sheet 11/10 -DBK3 'L3 PE - busbar' has a 51 px gap).
PHASE_PIN_PREFIX_MIN_GAP_PX = 30


def split_phase_pin_prefix(para: Dict, detections: List[Dict],
                           min_gap_px: int = PHASE_PIN_PREFIX_MIN_GAP_PX
                           ) -> Tuple[Optional[List[List[str]]],
                                      Optional[List[List[Dict]]]]:
    """Rule R: split a leading phase-pin token (L1/L2/L3, V1/V2/V3)
    off the front of a paragraph when its glyph is separated from the
    next word by a wide horizontal gap.

    Target shape (sheet 11/10 -DBK3 bottom phase row):
      Google Vision returns ['L3', 'PE', '-', 'busbar'] as one
      paragraph because the L3 phase pin and the adjacent 'PE-busbar'
      wire label happen to share a y-row.  Without splitting, the L3
      anchor is invisible to the line tracer's shared-row guard and
      to Rule Q's phase-pin row completion.

    Guards (regression-safe across the corpus):
      a) words[0] must match ^[LV][1-3]$ exactly (pre-fuzz).  Cases
         like 'LZ-SPARE-HVR-GCS' on 10/101 are protected because the
         OCR token 'LZ' (corrected to L2 only by Rule C, later) does
         not match.
      b) words[1]'s glyph must be to the RIGHT of words[0]'s glyph.
         Filters out vertically-stacked or rotated paragraphs where
         Google's word order does not follow x-order (e.g. 'L2 O'
         on 11/5 and 11/6 has the 'O' glyph left of 'L2').
      c) Glyph gap >= min_gap_px.  Tight gaps mean a hyphen-joined
         compound label whose dashes Google split into separate
         words (e.g. 'L2-SPARE-HVR-GCS' has 3 px gaps); wide gaps
         mean whitespace-separated tokens.
    """
    words = para.get("words", [])
    if len(words) < 2:
        return None, None
    if not _PHASE_PIN_RE.match(words[0]):
        return None, None

    candidates = words_inside_paragraph(detections, para)
    g0 = next((g for g in candidates if g.get("text") == words[0]), None)
    g1 = next((g for g in candidates if g.get("text") == words[1]), None)
    if g0 is None or g1 is None:
        return None, None

    gap = g1["x"] - (g0["x"] + g0["width"])
    if gap < min_gap_px:
        return None, None

    return [[words[0]], words[1:]], None


def split_digit_groups(para: Dict, detections: List[Dict],
                       threshold: int) -> Tuple[
                           Optional[List[List[str]]], Optional[List[List[Dict]]]]:
    """Rule F: split all-digit paragraphs at glyph gaps over threshold."""
    words = para.get("words", [])
    if not words or not all(w.isdigit() for w in words):
        return None, None
    if len(words) < 2:
        return None, None

    glyphs = words_inside_paragraph(detections, para)
    if len(glyphs) < 2:
        return None, None

    orientation = "vertical" if para["height"] > para["width"] * 2 else "horizontal"
    if orientation == "horizontal":
        glyphs.sort(key=lambda g: g["x"])
    else:
        glyphs.sort(key=lambda g: g["y"])

    groups = [[glyphs[0]]]
    for i in range(1, len(glyphs)):
        prev, curr = glyphs[i - 1], glyphs[i]
        if orientation == "horizontal":
            gap = curr["x"] - (prev["x"] + prev["width"])
        else:
            gap = curr["y"] - (prev["y"] + prev["height"])
        if gap > threshold:
            groups.append([curr])
        else:
            groups[-1].append(curr)

    if len(groups) == 1:
        return None, None

    word_groups = [[g["text"] for g in grp] for grp in groups]
    return word_groups, groups


def _classify_for_fuzz(token: str, known_phases: Set[str],
                       known_voltage: Set[str],
                       known_locations: Set[str],
                       known_motor_terminals: Set[str]
                       ) -> Optional[Set[str]]:
    """Decide which known-set a token should be fuzz-checked against.

    Only returns a set when the token's shape strongly suggests it
    should be one of these specific labels. This is how we avoid
    accidentally fuzz-correcting arbitrary text like 'MAIN' to 'N'.
    """
    # Location codes: start with '+', 4 chars total (+XXX)
    if token.startswith("+") and len(token) == 4:
        return known_locations
    # Phase labels: 2 chars, starts with L or P
    if len(token) == 2 and token[0] in ("L", "P", "N"):
        return known_phases
    # Voltage inputs: 2 chars, starts with V
    if len(token) == 2 and token[0] == "V":
        return known_voltage
    # Motor terminals: 2 chars, anything not already routed above.
    # Covers digit+letter ('1U', '2v'), letter+digit ('U2'), and
    # Z-prefixed OCR errors ('Zu', 'ZW') — the fuzz tiebreaker on
    # the Z<->2 confusion pair picks the right correction.
    if len(token) == 2:
        return known_motor_terminals
    return None


_MOTOR_TERMINAL_RE = re.compile(r"^([1-9])([UVWuvw])$")


def _synthesize_motor_row_siblings(out: List[Dict],
                                   y_tolerance: int = 15) -> List[Dict]:
    """Rule M: append synthesized motor-terminal paragraphs to fill
    partial U/V/W rows.

    Returns a list of new synthesized paragraph dicts to append to
    `out`.  Returns [] if no motor terminals are detected, or if no
    row has 2+ siblings to derive spacing from.

    Each synthesized paragraph has:
      - text_normalized matching '\\d[UVWuvw]'
      - rule='M', origin_idx=-1, synthesized=True
      - tight=False (bbox not from glyph data)
      - synthesized_from: list of origin_idx of detected siblings
    """
    import statistics
    from collections import defaultdict

    # Collect motor terminal paragraphs with parsed (digit, letter, idx)
    motors = []
    for p in out:
        text = p.get("text_normalized") or p.get("text_nospace", "")
        if text.startswith("*"):
            text = text[1:]
        m = _MOTOR_TERMINAL_RE.match(text)
        if not m:
            continue
        motors.append({
            "digit": m.group(1),
            "letter": m.group(2),
            "letter_idx": "uvw".index(m.group(2).lower()),
            "x": p["x"], "y": p["y"],
            "width": p["width"], "height": p["height"],
            "cx": p["x"] + p["width"] // 2,
            "cy": p["y"] + p["height"] // 2,
            "para": p,
        })

    if not motors:
        return []

    # Group by digit; within each digit, group consecutive y values
    # (within y_tolerance) into motor instances.
    instances = []
    by_digit = defaultdict(list)
    for m in motors:
        by_digit[m["digit"]].append(m)

    for digit, members in by_digit.items():
        members.sort(key=lambda mm: mm["cy"])
        groups = [[members[0]]]
        for mm in members[1:]:
            if abs(mm["cy"] - groups[-1][-1]["cy"]) <= y_tolerance:
                groups[-1].append(mm)
            else:
                groups.append([mm])
        for g in groups:
            instances.append({"digit": digit, "members": g})

    # Sheet-wide median spacing — from all instances with 2+ members.
    all_spacings = []
    for inst in instances:
        if len(inst["members"]) < 2:
            continue
        sorted_m = sorted(inst["members"], key=lambda mm: mm["letter_idx"])
        for i in range(1, len(sorted_m)):
            dx = sorted_m[i]["cx"] - sorted_m[i - 1]["cx"]
            di = sorted_m[i]["letter_idx"] - sorted_m[i - 1]["letter_idx"]
            if di > 0:
                all_spacings.append(dx / di)

    if not all_spacings:
        # No sheet-wide spacing to fall back on.  Skip synthesis for
        # rows with only one detected sibling.
        sheet_spacing = None
    else:
        sheet_spacing = statistics.median(all_spacings)

    synthesized = []
    for inst in instances:
        members = inst["members"]
        digit = inst["digit"]
        present_letters = {mm["letter_idx"] for mm in members}
        missing_letters = {0, 1, 2} - present_letters
        if not missing_letters:
            continue

        # Choose spacing
        if len(members) >= 2:
            local = []
            sorted_m = sorted(members, key=lambda mm: mm["letter_idx"])
            for i in range(1, len(sorted_m)):
                dx = sorted_m[i]["cx"] - sorted_m[i - 1]["cx"]
                di = sorted_m[i]["letter_idx"] - sorted_m[i - 1]["letter_idx"]
                if di > 0:
                    local.append(dx / di)
            spacing = statistics.median(local) if local else sheet_spacing
        else:
            spacing = sheet_spacing

        if spacing is None:
            # Single sibling and no fallback — skip.
            continue

        # Reference: leftmost detected sibling
        ref = min(members, key=lambda mm: mm["letter_idx"])
        ref_cx = ref["cx"]
        ref_idx = ref["letter_idx"]
        cy = int(statistics.median(mm["cy"] for mm in members))
        width = int(statistics.median(mm["width"] for mm in members))
        height = int(statistics.median(mm["height"] for mm in members))

        # Case from majority of detected siblings.
        upper = sum(1 for mm in members if mm["letter"].isupper())
        use_upper = upper >= (len(members) - upper)

        for letter_idx in sorted(missing_letters):
            letter = ("UVW" if use_upper else "uvw")[letter_idx]
            text = digit + letter
            cx = int(round(ref_cx + (letter_idx - ref_idx) * spacing))
            x = cx - width // 2
            y = cy - height // 2
            synthesized.append({
                "text_nospace": text,
                "text_joined": text,
                "text_normalized": text,
                "text_kind": "note",
                "words": [text],
                "word_count": 1,
                "x": x, "y": y, "width": width, "height": height,
                "orientation": "horizontal",
                "origin_idx": -1,
                "sub_idx": 0,
                "rule": "M",
                "tight": False,
                "synthesized": True,
                "synthesized_from": [
                    mm["para"].get("origin_idx", -1) for mm in members
                ],
            })

    return synthesized


# Rule Q: phase-pin row completion.
# Phase pins are L1/L2/L3 or V1/V2/V3 labels on 3-phase device pin rows.
_PHASE_PIN_RE = re.compile(r"^([LV])([1-3])$")
# Per-digit spacing cap.  Real device pin rows are tightly spaced
# (DBK1 row on sheet 11/7 measured ~132 px between L2 and L3).
# Anything wider strongly suggests two unrelated pins, not a partial
# triplet.  300 px gives plenty of headroom for sparser layouts.
PHASE_PIN_MAX_SPACING_PX = 300


def _synthesize_phase_pin_siblings(out: List[Dict],
                                   y_tolerance: int = 8,
                                   max_spacing: int = PHASE_PIN_MAX_SPACING_PX,
                                   sheet_width: int = 5183) -> List[Dict]:
    """Rule Q: synthesize a missing phase-pin sibling (L1/L2/L3 or
    V1/V2/V3) when exactly 2 of the 3 are detected on the same y-row
    with the same letter prefix.

    Mirrors Rule M's algorithm but for phase-pin triplets instead of
    motor terminal triplets.  Returns synthesized paragraph dicts;
    caller appends them to `out`.

    Guards (see docstring at top of module — Rule Q):
      a) digits must be distinct (skip ['L2','L2'] etc.)
      b) per-digit spacing <= max_spacing
      c) projected x for the missing sibling on-page (0 <= cx <= sheet_width)
    """
    import statistics
    from collections import defaultdict

    pins = []
    for p in out:
        text = p.get("text_normalized") or p.get("text_nospace") or ""
        if text.startswith("*"):
            text = text[1:]
        m = _PHASE_PIN_RE.match(text)
        if not m:
            continue
        pins.append({
            "letter": m.group(1),
            "digit": int(m.group(2)),
            "x": p["x"], "y": p["y"],
            "width": p["width"], "height": p["height"],
            "cx": p["x"] + p["width"] // 2,
            "cy": p["y"] + p["height"] // 2,
            "para": p,
        })

    if len(pins) < 2:
        return []

    by_letter = defaultdict(list)
    for pin in pins:
        by_letter[pin["letter"]].append(pin)

    synthesized = []
    for letter, members in by_letter.items():
        members.sort(key=lambda mm: mm["cy"])
        rows = [[members[0]]]
        for mm in members[1:]:
            if abs(mm["cy"] - rows[-1][-1]["cy"]) <= y_tolerance:
                rows[-1].append(mm)
            else:
                rows.append([mm])

        for row in rows:
            if len(row) != 2:
                continue
            s = sorted(row, key=lambda mm: mm["digit"])
            d1, d2 = s[0]["digit"], s[1]["digit"]
            # Guard (a): distinct digits
            if d1 == d2:
                continue
            # Guard (b): per-digit spacing
            digit_diff = d2 - d1
            spacing = abs(s[1]["cx"] - s[0]["cx"]) / digit_diff
            if spacing > max_spacing:
                continue
            # Find missing digit
            missing_digit = ({1, 2, 3} - {d1, d2}).pop()
            # Project x for missing sibling
            anchor = s[0]
            miss_cx = int(round(
                anchor["cx"] + (missing_digit - anchor["digit"]) * spacing
            ))
            # Guard (c): on-page
            if miss_cx < 0 or miss_cx > sheet_width:
                continue

            cy = int(statistics.median(mm["cy"] for mm in row))
            width = int(statistics.median(mm["width"] for mm in row))
            height = int(statistics.median(mm["height"] for mm in row))

            text = f"{letter}{missing_digit}"
            x = miss_cx - width // 2
            y = cy - height // 2
            synthesized.append({
                "text_nospace": text,
                "text_joined": text,
                "text_normalized": text,
                "text_kind": "note",
                "words": [text],
                "word_count": 1,
                "x": x, "y": y, "width": width, "height": height,
                "orientation": "horizontal",
                "origin_idx": -1,
                "sub_idx": 0,
                "rule": "Q",
                "tight": False,
                "synthesized": True,
                "synthesized_from": [
                    mm["para"].get("origin_idx", -1) for mm in row
                ],
            })

    return synthesized


# Patterns that constitute a "valid label" for Rule N's safety check.
# A leading-'I' token is stripped only if the bare result matches one
# of these.  Conservative — random tokens like 'IN' or 'IS' don't match.
_LEADING_I_PATTERNS = [
    re.compile(r"^[A-Za-z]\d{1,2}$"),         # X1, V2, K3 — terminals
    re.compile(r"^\d{1,3}$"),                  # 1, 14, 100 — digit terminals
    re.compile(r"^\d[uvwpUVWP]$"),             # 2u, 4U, 3P — motor / phase pins
    re.compile(r"^[A-Za-z0-9\-:]+PE$"),        # 10HTR1PE — PE wire labels (1+ before PE)
    re.compile(r"^[A-Za-z0-9]+GN$"),           # 1GN, etc.
    re.compile(r"^PE$"),                        # bare protective earth label
    re.compile(r"^GN$"),                        # bare ground / green wire color
]


def _strip_leading_i(p: Dict) -> bool:
    """Rule N: strip a leading 'I' OCR artifact from a paragraph whose
    text starts with 'I'.  The leading I is a thin vertical wire stroke
    that Google read as a character.  We never substitute a '1' for
    the I — we don't fabricate characters that may not be there.

    Examples:
      'IX1' -> 'X1'     (wire stroke before X1)
      'IPE' -> 'PE'     (wire stroke before PE)
      'IGN' -> 'GN'     (wire stroke before GN)

    Applied only when the stripped result matches a known label
    pattern, so 'IN', 'IS', 'IT' etc. are left alone.

    Returns True if the paragraph was modified.
    """
    text = p.get("text_nospace", "")
    if text.startswith("*"):
        text = text[1:]
    if not text or not text.startswith("I") or len(text) < 2:
        return False

    stripped = text[1:]
    if not any(rx.match(stripped) for rx in _LEADING_I_PATTERNS):
        return False

    # Update words.  Two shapes from Google to handle:
    #   ['IX1']      (single glued token)  -> ['X1']
    #   ['I', 'X1']  (two words)           -> ['X1']
    words = list(p.get("words", []))
    if not words:
        return False
    if len(words) == 1 and words[0].startswith("I"):
        words = [stripped]
    elif words[0] == "I":
        words = words[1:]
    elif words[0].startswith("I"):
        words[0] = words[0][1:]
    else:
        return False

    p["words"] = words
    p["word_count"] = len(words)
    p["text_nospace"] = "".join(words)
    p["text_joined"] = " ".join(words)
    if "text_normalized" in p:
        p["text_normalized"] = "".join(words)

    # Audit trail in the same channel as Rules C/L.
    existing = p.get("fuzz_corrections", [])
    existing.append({
        "index": 0, "original": text, "corrected": stripped,
        "rule": "N",
    })
    p["fuzz_corrections"] = existing
    return True


# Rule P: leading '1' OCR artifact for slash cross-refs.  Pattern is
# narrow — single digit before and after the decimal — to minimise
# false positives on legitimate measurements ('120.5', '12.5' etc).
LEADING_1_AS_SLASH_RE = re.compile(r"^1(\d\.\d)$")


def _correct_leading_1_as_slash(p: Dict) -> bool:
    """Rule P: replace a leading '1' with '/' on tokens matching
    '^1\\d\\.\\d$'.  Google misreads a slash glyph as digit '1' on
    small/dense labels — '/8.8' becomes '18.8' in the OCR output.

    Examples:
      '18.8' -> '/8.8'   (sheet 11/10 upper-left case)
      '17.5' -> '/7.5'

    Bbox is unchanged; the corrected token sits at the same position
    Vision detected the original.

    Returns True if the paragraph was modified.
    """
    text = p.get("text_nospace", "")
    if text.startswith("*"):
        text = text[1:]
    m = LEADING_1_AS_SLASH_RE.match(text)
    if not m:
        return False

    new_nospace = "/" + m.group(1)

    words = list(p.get("words", []))
    if not words:
        return False
    # Most likely shape: a single glued token ('18.8').
    if len(words) == 1 and words[0] == text:
        new_words = [new_nospace]
    else:
        # Unexpected tokenization — leave alone rather than risk
        # corrupting the words list.
        return False

    p["words"] = new_words
    p["word_count"] = len(new_words)
    p["text_nospace"] = new_nospace
    p["text_joined"] = new_nospace
    if "text_normalized" in p:
        p["text_normalized"] = new_nospace

    existing = p.get("fuzz_corrections", [])
    existing.append({
        "index": 0, "original": text, "corrected": new_nospace,
        "rule": "P",
    })
    p["fuzz_corrections"] = existing
    return True


# Rule S: same-row neighbor distance for the '0' -> '9' correction.
# The '&'/'8' guard token must lie within these tolerances to count
# as a co-occurring misread on the same terminal row.
RULE_S_NEIGHBOR_X_PX = 150
RULE_S_NEIGHBOR_Y_PX = 10


def _apply_rule_s_correction(p: Dict, new_text: str, original: str) -> None:
    """Rewrite a single-char paragraph's text fields to `new_text`,
    preserving any leading '*' Excel escape and the bbox.  Records the
    correction in fuzz_corrections (matching Rule P's convention)."""
    star = "*" if p.get("text_nospace", "").startswith("*") else ""
    new_nospace = star + new_text
    p["text_nospace"] = new_nospace
    p["text_joined"] = new_nospace
    p["words"] = [new_text]
    p["word_count"] = 1
    if "text_normalized" in p:
        p["text_normalized"] = new_text
    existing = p.get("fuzz_corrections", [])
    existing.append({
        "index": 0, "original": original, "corrected": new_text,
        "rule": "S",
    })
    p["fuzz_corrections"] = existing


def _fuzz_single_char_misread(out: List[Dict]) -> int:
    """Rule S: correct two single-character OCR misreads that Google
    Vision produces on terminal-numbering rows:

      bare '&' -> '8'   (digit 8 read as ampersand)
      bare '0' -> '9'   (digit 9 read as zero)

    Documented case: sheet 10/103 FAN CONTROLLER terminal row at
    cy~918 — terminals 1-12 are labelled across the row, but Google
    misreads the '8' as '&' and the '9' as '0', leaving the line
    tracer without anchors on those two positions.

    Guards:
      a) '&' -> '8'  fires unconditionally on any single-char paragraph
         whose text_nospace is exactly '&'.  Across the full corpus
         only ONE bare '&' exists (the FAN CONTROLLER 8 misread),
         so blanket replacement is safe.
      b) '0' -> '9'  fires only when a same-row neighbor (within
         RULE_S_NEIGHBOR_X_PX horizontally and RULE_S_NEIGHBOR_Y_PX
         vertically) is itself a bare '8' (or just-corrected '&').
         This protects legitimate '0 AWG' wire-spec rows like sheet
         10/102 cy~2946 (21 bare zeros, no neighboring '8' / '&'),
         which would otherwise be clobbered.

    The '&' correction runs first so that just-corrected '8's count
    as guard tokens for the subsequent '0' -> '9' check.
    Returns total number of corrections applied.
    """
    def _bare(p: Dict) -> str:
        t = p.get("text_nospace") or ""
        return t[1:] if t.startswith("*") else t

    corrections = 0

    # Pass 1: '&' -> '8' (unconditional)
    for p in out:
        if _bare(p) == "&":
            _apply_rule_s_correction(p, "8", "&")
            corrections += 1

    # Pass 2: '0' -> '9' (gated on same-row '8' neighbor)
    eights = [p for p in out if _bare(p) == "8"]
    for p in out:
        if _bare(p) != "0":
            continue
        cx_p = p["x"] + p["width"] // 2
        cy_p = p["y"] + p["height"] // 2
        for q in eights:
            if q is p:
                continue
            cx_q = q["x"] + q["width"] // 2
            cy_q = q["y"] + q["height"] // 2
            if (abs(cy_p - cy_q) <= RULE_S_NEIGHBOR_Y_PX
                    and abs(cx_p - cx_q) <= RULE_S_NEIGHBOR_X_PX):
                _apply_rule_s_correction(p, "9", "0")
                corrections += 1
                break

    return corrections


def _strip_leading_noise_dot(p: Dict) -> bool:
    """Rule L: strip leading '.' OCR noise from './N.N' patterns.

    Operates on text_nospace.  If it matches '^\\.(/\\d+\\.\\d+)$',
    drop the leading '.' from text_nospace, text_joined, words, and
    text_normalized.  Bbox is unchanged.

    Returns True if the paragraph was modified.
    """
    text = p.get("text_nospace", "")
    if not text:
        return False
    m = LEADING_DOT_XREF_RE.match(text)
    if not m:
        return False

    new_nospace = m.group(1)  # e.g. '/4.2'

    # Rebuild words.  Three input shapes from Google to handle:
    #   ['./4.2']         -> ['/4.2']
    #   ['.', '/4.2']     -> ['/4.2']
    #   ['.', '/', '4.2'] -> ['/', '4.2']
    words = list(p.get("words", []))
    if not words:
        return False
    if len(words) == 1 and words[0].startswith("./"):
        new_words = [words[0][1:]]
    elif words[0] == ".":
        new_words = words[1:]
    else:
        # Unexpected shape — leave the paragraph alone rather than
        # corrupt its words list.
        return False

    p["words"] = new_words
    p["word_count"] = len(new_words)
    p["text_nospace"] = new_nospace
    p["text_joined"] = " ".join(new_words)
    if "text_normalized" in p:
        p["text_normalized"] = new_nospace

    # Audit trail in the same channel as Rule C corrections.
    existing = p.get("fuzz_corrections", [])
    existing.append({"index": -1, "original": text, "corrected": new_nospace,
                     "rule": "L"})
    p["fuzz_corrections"] = existing
    return True


def _fuzz_correct_paragraph(p: Dict, known_phases: Set[str],
                            known_voltage: Set[str],
                            known_locations: Set[str],
                            known_motor_terminals: Set[str]) -> bool:
    """Apply Rule C to a single paragraph's words in place.

    Returns True if at least one correction was made.
    """
    words = p.get("words", [])
    if not words:
        return False

    corrections = []
    for i, w in enumerate(words):
        target_set = _classify_for_fuzz(
            w, known_phases, known_voltage, known_locations,
            known_motor_terminals,
        )
        if target_set is None:
            continue
        fix = fuzz_correct(w, target_set)
        if fix is not None:
            corrections.append((i, w, fix))

    if not corrections:
        return False

    new_words = list(words)
    for i, _old, fix in corrections:
        new_words[i] = fix

    p["words"] = new_words
    p["text_nospace"] = "".join(new_words)
    p["text_joined"] = " ".join(new_words)

    # Record the corrections so downstream can audit
    existing = p.get("fuzz_corrections", [])
    existing.extend([{"index": i, "original": old, "corrected": fix}
                     for i, old, fix in corrections])
    p["fuzz_corrections"] = existing
    return True


def _try_all_rules(p: Dict, detections: List[Dict], sections: Set[str],
                   digit_gap_threshold: int
                   ) -> Tuple[Optional[List[List[str]]], Optional[str],
                              Optional[List[List[Dict]]]]:
    """Try each split rule on paragraph p in priority order.
    Returns (groups, rule_name, per_group_glyphs) on the first fire,
    or (None, None, None) if no rule fires."""
    words = p.get("words", [])

    # Rules A and B (word-level splits, no glyph info needed)
    groups, rule = split_by_rules(words, sections)
    if len(groups) > 1:
        return groups, rule, None

    # Rule G — multi-decimal tail
    g_groups, g_glyphs = split_decimal_tail(p, detections, sections)
    if g_groups is not None:
        return g_groups, "G", g_glyphs

    # Rule H — wire label + sheet cross-ref
    h_groups, h_glyphs = split_wirelabel_crossref(p, detections)
    if h_groups is not None:
        return h_groups, "H", h_glyphs

    # Rule J — single-token '/NN.N-<anything>' glue
    j_groups, j_glyphs = split_glued_crossref_dash(p, detections)
    if j_groups is not None:
        return j_groups, "J", j_glyphs

    # Rule O — 2-line stacked device-cabinet label glue (any family)
    o_groups, o_glyphs = split_device_cabinet_modifier(p, detections)
    if o_groups is not None:
        return o_groups, "O", o_glyphs

    # Rule K — pin-row glue: every word is an individual label/xref
    k_groups, k_glyphs = split_pin_row(p, detections)
    if k_groups is not None:
        return k_groups, "K", k_glyphs

    # Rule R — phase-pin prefix split: leading L1/L2/L3 (or V1/V2/V3)
    # separated from the rest by a wide glyph gap.  Runs after K so
    # all-pin rows ('L1 L2 L3') stay K's responsibility.
    r_groups, r_glyphs = split_phase_pin_prefix(p, detections)
    if r_groups is not None:
        return r_groups, "R", r_glyphs

    # Rule F — pure-digit gap split (kept as fallback for ambiguous
    # all-digit cases Rule K may not catch)
    f_groups, f_glyphs = split_digit_groups(p, detections, digit_gap_threshold)
    if f_groups is not None:
        return f_groups, "F", f_glyphs

    return None, None, None


def _split_recursively(p: Dict, detections: List[Dict], sections: Set[str],
                       digit_gap_threshold: int,
                       depth: int = 0, max_depth: int = 10
                       ) -> List[Dict]:
    """Apply split rules to p, then recurse into each sub-paragraph.

    Keeps splitting until no rule fires or max_depth is reached.
    This is what lets Rule G run on sub-groups produced by Rule A
    (e.g. '=11/2.20=11/2.20' -> two '=11/2.20' -> each becomes
    '=11/2.2' + '0').
    """
    if depth >= max_depth:
        # Safety guard; in practice rules strictly shrink the input
        return [{**p, "rule": p.get("rule", ""),
                 "tight": p.get("tight", False)}]

    groups, rule, per_group_glyphs = _try_all_rules(
        p, detections, sections, digit_gap_threshold
    )

    if groups is None:
        # No rule fired — return p with defaults filled in
        unchanged = {**p}
        unchanged.setdefault("rule", "")
        unchanged.setdefault("tight", False)
        return [unchanged]

    # A rule fired — build sub-paragraphs
    if per_group_glyphs is None:
        candidates = words_inside_paragraph(detections, p)
        per_group_glyphs = match_words_to_groups(groups, candidates)

    result = []
    for group_idx, (group, glyphs) in enumerate(zip(groups, per_group_glyphs)):
        bbox = compute_sub_bbox(glyphs)
        if bbox is None:
            # Fallback — evenly divide the parent bbox along the major axis
            n = len(groups)
            frac_h = p["height"] // n
            bbox = (p["x"], p["y"] + group_idx * frac_h, p["width"], frac_h)
            tight = False
        else:
            tight = True
        x, y, w, h = bbox

        sub_p = {
            "text_nospace": "".join(group),
            "text_joined": " ".join(group),
            "words": group,
            "word_count": len(group),
            "x": x, "y": y, "width": w, "height": h,
            "orientation": "vertical" if h > w * 2 else "horizontal",
            "rule": rule,
            "tight": tight,
        }

        # Recurse — try to split this sub-paragraph further
        result.extend(_split_recursively(
            sub_p, detections, sections, digit_gap_threshold,
            depth=depth + 1, max_depth=max_depth
        ))

    return result


def apply_filter(paragraphs: List[Dict], detections: List[Dict],
                 sections: Set[str],
                 locations: Optional[Set[str]] = None,
                 digit_gap_threshold: int = DEFAULT_DIGIT_GAP_THRESHOLD_PX
                 ) -> List[Dict]:
    """Apply all split rules to the paragraph list, recursively.

    Rules are applied in priority order (A, B, G, H, F), and whenever
    a rule fires it is tried again on each resulting sub-paragraph.
    This ensures e.g. Rule G cleans up '2.20' tails left behind by
    Rule A splits.  Rule C (fuzz correction) runs as a final pass on
    every surviving paragraph.

    Returns a new list of filtered paragraphs. Each entry has the
    standard paragraph fields (text_nospace, text_joined, words,
    x, y, width, height, orientation) plus:
      - origin_idx : index into the original paragraph list
      - sub_idx    : 0..N serial within an origin
      - rule       : '' if unchanged, else the last rule that split
                     this sub-paragraph (A/B/F/G/H)
      - tight      : True if bbox came from glyph detections
      - fuzz_corrections : list of {index, original, corrected} entries
                           if Rule C corrected any tokens

    Args:
        locations: Known location codes; used by Rule C fuzz correction.
    """
    known_locations = locations or set()

    out = []
    for orig_idx, p in enumerate(paragraphs):
        sub_paragraphs = _split_recursively(
            p, detections, sections, digit_gap_threshold
        )
        for sub_idx, sub_p in enumerate(sub_paragraphs):
            sub_p["origin_idx"] = orig_idx
            sub_p["sub_idx"] = sub_idx
            out.append(sub_p)

    # Rule L — strip leading '.' OCR noise from './N.N' xrefs.
    for p in out:
        _strip_leading_noise_dot(p)

    # Rule N — strip / substitute leading 'I' wire-stroke artifact.
    for p in out:
        _strip_leading_i(p)

    # Rule P — replace leading '1' with '/' for slash-misread tokens.
    for p in out:
        _correct_leading_1_as_slash(p)

    # Rule C — fuzz-correct OCR errors against known label sets.
    for p in out:
        _fuzz_correct_paragraph(
            p,
            KNOWN_PHASES,
            KNOWN_VOLTAGE_INPUTS,
            known_locations,
            KNOWN_MOTOR_TERMINALS,
        )

    # Rule S — single-char misreads on terminal-number rows ('&' -> '8',
    # gated '0' -> '9').  Runs after C so any '8' produced by fuzz
    # correction can act as a guard token for the '0' check.
    _fuzz_single_char_misread(out)

    # Annotate each paragraph with text_normalized (clean, no Excel
    # escape — same as text_nospace) and text_kind classification.
    # text_normalized is a convenience for programmatic consumers like
    # search-db so they don't have to strip the '*' prefix themselves.
    for p in out:
        p["text_normalized"] = p.get("text_nospace", "")
        p["text_kind"] = classify_text_kind(p["text_normalized"])

    # Rule M — synthesize missing motor-terminal siblings (e.g. 1U/1V
    # when only 1W was OCR-detected).  Runs AFTER text_normalized and
    # text_kind annotation so its row scan can read the same fields,
    # and AFTER Rule C so fuzz-corrected siblings count toward the row.
    synthesized = _synthesize_motor_row_siblings(out)
    if synthesized:
        for sub_idx, p in enumerate(synthesized):
            p["origin_idx"] = -1
            p["sub_idx"] = sub_idx
        out.extend(synthesized)

    # Rule Q — synthesize missing phase-pin siblings (L1/L2/L3 or
    # V1/V2/V3 on 3-phase device pin rows).  Mirrors Rule M but for
    # phase pins.  Runs after Rule M so motor-row-derived spacing
    # doesn't conflict.
    phase_synthesized = _synthesize_phase_pin_siblings(out)
    if phase_synthesized:
        next_sub = sum(1 for p in out if p.get("origin_idx") == -1)
        for i, p in enumerate(phase_synthesized):
            p["origin_idx"] = -1
            p["sub_idx"] = next_sub + i
        out.extend(phase_synthesized)

    return out
