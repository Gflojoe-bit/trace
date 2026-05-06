# OCR — Generalize Rule O Beyond CONT (Investigation Follow-Up)

**Branch:** `claude/friendly-mendel`
**Forwarded from:** line-tracer chat (`claude/trace-fixes`)
**Date:** 2026-05-05
**Follow-up to:** `OCR_CONT_LABEL_GLUE.md` and Rule O (commit `b95bb26`)

---

## TL;DR

Rule O ships with a CONT-specific regex. The exact same OCR glue
pattern — device label and `+E<digits>` cabinet modifier merged into
one paragraph with doubled bbox height — also hits **`-DBK*`** and
**`-S*`** devices on sheet 11/10.  These currently slip past Rule O
unchanged.

| OCR text (current) | bbox       | should be              | sheet  |
|--------------------|------------|------------------------|--------|
| `-DBK1+E20`        | 165 × **89** | `-DBK1`  +  `+E20`     | 11/10  |
| `-DBK3+E20`        | 173 × **87** | `-DBK3`  +  `+E20`     | 11/10  |
| `-S10+E20`         | 122 × **89** | `-S10`   +  `+E20`     | 11/10  |

For comparison, `-DBK2` at (595, 1045) on the same sheet has bbox
172 × **43** — single-line height, no glue, no rule needed there.
The doubled height (~87-89 px = 2× normal label line height of 43-46 px)
is the consistent signal that Rule O already keys on.

---

## Why this matters downstream

Same as the original CONT case:

- The line tracer's DBK family regex `^-DBK[0-9]+[A-Z]?$` doesn't match
  `-DBK1+E20` — so no DBK template fires for these devices, no seeds
  emitted, no traces.
- `-S10+E20` has no template at all yet, but the same glue would block
  any future S-family template.
- The cabinet info (`+E20`) is buried inside the device label string
  and unavailable to downstream consumers as a separate field.

---

## Why the original Rule O missed this

The investigation note that produced Rule O (`OCR_CONT_LABEL_GLUE.md`)
included a "Future-proofing" section near the bottom suggesting:

```python
PAT = re.compile(r'^(-[A-Z]+[0-9]+[A-Z]?)(\+[A-Z][0-9]+)$')
```

That generalized pattern would catch all device-family-with-cabinet
glue.  The implementation that landed is CONT-only:

```python
m = re.match(r'^(-CONT[0-9]+)(\+E[0-9]+)$', t)
```

Probably fine as a first pass — wait for evidence of the same pattern
on other families before generalizing.  Sheet 11/10 just provided that
evidence.

---

## Proposed Rule O extension

Replace the CONT-only regex with the family-agnostic pattern:

```python
GLUE_PAT = re.compile(r'^(-[A-Z]+[0-9]+[A-Z]?)(\+[A-Z][0-9]+)$')

def rule_O_split_device_cabinet(filtered):
    out = []
    for p in filtered:
        t = (p.get('text_normalized') or '').strip()
        m = GLUE_PAT.match(t)
        if m and p['height'] > 60:    # ~2× line height guard, unchanged
            base, mod = m.group(1), m.group(2)
            half_h = p['height'] / 2
            p_dev = dict(p, text_normalized=base, text_joined=base,
                        height=half_h,
                        center_y=p['y'] + half_h / 2,
                        rule_O_applied=True, original_text=t)
            p_mod = dict(p, text_normalized=mod, text_joined=mod,
                        height=half_h,
                        y=p['y'] + half_h,
                        center_y=p['y'] + half_h + half_h / 2,
                        rule_O_applied=True, original_text=t)
            out.append(p_dev)
            out.append(p_mod)
        else:
            out.append(p)
    return out
```

The pattern `(-[A-Z]+[0-9]+[A-Z]?)(\+[A-Z][0-9]+)$` matches:

- `-CONT10+E13` → `-CONT10`, `+E13` (already working under Rule O v1)
- `-DBK1+E20`   → `-DBK1`, `+E20`
- `-DBK3+E20`   → `-DBK3`, `+E20`
- `-S10+E20`    → `-S10`, `+E20`
- Future cases: `-MSP14A+E13`, `-CB7+E20`, `-CT3+E20`, etc.

The regex requires:
- Leading `-` followed by all-caps letters (1+) for the family prefix
- Then digits (1+) and an optional single trailing letter (e.g. `-CB10A`)
- Then literal `+`, an uppercase letter, and digits (1+) for the cabinet
- Anchored start-to-end (`^...$`) — won't fire on partial matches

---

## Verification

After Rule O extension, expected before/after on sheet 11/10:

```
BEFORE                            AFTER
─────────────────────────         ──────────────────────────
-DBK1+E20  bbox 165×89    →       -DBK1     bbox 165×44
                                  +E20      bbox 165×44 (offset y by half)
-DBK3+E20  bbox 173×87    →       -DBK3     bbox 173×43
                                  +E20      bbox 173×43
-S10+E20   bbox 122×89    →       -S10      bbox 122×44
                                  +E20      bbox 122×44
```

Existing -DBK2 (single-line bbox 43 px tall) stays untouched — the
height guard prevents misfire.

### Line-tracer side

Once the labels split, the existing DBK family regex `^-DBK[0-9]+[A-Z]?$`
matches the cleaned `-DBK1` / `-DBK3` and the dbk_9pin / dbk_6pin_compressed
variants will fire normally.  No tracer change needed.

`-S10` doesn't yet have a template family on the tracer side — once
its label is clean, we can add an S_FAMILY when needed.  Until then,
the cleaned `-S10` paragraph just sits in the CSV unmatched, which is
fine.

---

## Cross-reference

- `OCR_CONT_LABEL_GLUE.md` — original CONT-glue investigation that
  produced Rule O v1.
- Commit `b95bb26` — Rule O v1 implementation (CONT-specific).
- Line-tracer worktree `claude/trace-fixes`, branch tip `6499c45`:
  the CONT family already uses the permissive regex
  `^-CONT[0-9]+(?:\+E[0-9]+)?$` to absorb the glue as a hedge.
  Once this Rule O extension lands and CSVs are regenerated, the
  permissive regex still works — the cleaned form `-CONT10`
  matches it too.
