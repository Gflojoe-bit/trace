# Branch Audit Catalog - trace_crane_agent2
# Generated: 2026-03-18
# Purpose: Reference for cherry-picking into new consolidated branch

---

## BASE

### `main` (105 commits)
- trace_cli.py — Main CLI with Vision API integration
- api.py — FastAPI REST API wrapper
- demo_trace.py — Quick demo
- deep_connection_mapper.py — Advanced signal path tracing
- signal_tracer.py — Signal tracing for breaker closed signals
- core/parts_manager.py — Parts operations
- core/search.py — Schematic search
- core/validator.py — Parts validation
- trace/vision_analyzer.py — Claude Vision API integration
- trace/knowledge_base.py — JSON-based knowledge storage
- trace/section_manager.py — Section-based PDF organization
- trace/pdf_loader.py — PDF text extraction
- trace/pdf_image_converter.py — PDF to image with caching
- trace/training_interface.py — Natural language training mode
- Data: trace_knowledge.json, schematic_registry.json
- Schematics: 10.pdf, 10_parts.pdf, 11.pdf, 11_parts.pdf, 61.pdf

---

## ARCHITECTURE & TRAINING BRANCHES

### `claude/trace-crane-assistant-setup-011CUS8veJfeQ3PtL77rK1Ux` (33 commits)
**Purpose:** Agent-based architecture + training from annotated PDFs
- trace/vision_tools_review_agent.py (538 lines) — Vision+Tools review agent
- trace/connection_review_agent.py (221 lines) — Text-only quality review agent
- signal_tracer.py (361 lines) — Breaker signal tracing
- trace_power_path.py (299 lines) — L1/L2/L3 power distribution tracing
- train_from_annotated.py (526 lines) — Learn extraction rules from annotated examples
- fix_annotation_context.py, fix_circuit_and_terminal_rules.py, fix_component_rules.py, fix_yellow_box_rules.py
- check_available_models.py, compare_agent_modes.py, test_agent_review.py, view_learned_rules.py
- Docs: AGENT_MODES_GUIDE.md, AGENT_QUALITY_REVIEW.md, DEEP_CONNECTION_MAPPING.md, TRAINING_MODE.md
- Removed: detect_cb_symbol.py, detect_component_boxes.py, detect_schematic_lines.py, extract_symbol_components.py

### `claude/trace-crane-schematic-assistant-011CUbsZHSG1BrAemb1jVw6z` (40 commits)
**Purpose:** Learned rules system + quality scoring + vision debug
- train_from_annotated.py (597 lines) — Learns rules from annotated PDFs
- signal_tracer.py — Breaker closed signal tracing
- trace_power_path.py — Power path following
- trace/vision_tools_review_agent.py — Vision+Tools validation agent
- trace/connection_review_agent.py — Quality scoring (0-100)
- vision_debug.py — Visualizes Vision API detections
- tune_circles.py — Circle detection tuner
- deep_connection_mapper.py — Enhanced with learned rules + agent modes
- Docs: TRAINING_MODE.md, AGENT_MODES_GUIDE.md, AGENT_QUALITY_REVIEW.md

### `claude/trace-conversational-work-011CUbkH2iy3RYHVMRBfUWvz` (18 commits)
**Purpose:** Border detection + privacy + deployment planning
- analyze_assembly_structure.py (186 lines) — Border terminal detection
  - Dash-dot-dash borders = component assemblies
  - Solid-line borders = main cabinets
  - Border terminals = larger dots on borders
- sanitize_customer_data.py (231 lines) — PII removal from registry
- deep_connection_mapper.py — Enhanced with agent integration + retry logic
- test_border_terminal_json.py — JSON format validation
- Docs: ASSEMBLY_BORDER_DETECTION.md, MERGED_APPROACH_SUMMARY.md, BRANCH_COMPARISON.md
- Docs: DEPLOYMENT_PLAN.md, PRIVACY_SANITIZATION.md, QUICK_TEST_COMMANDS.md
- Docs: TEST_BORDER_TERMINALS.md, BORDER_TERMINAL_STATUS.md

### `remotes/trace1/claude/crane-trace-training-system-011CUR2jM274HvmH6GbxpWhY` (6 commits)
**Purpose:** Complete architecture redesign — 6-phase AI copilot
- src/database_builder.py — Searchable component database
- src/database_schema.py — SQLite schema
- src/ground_truth_labeler.py — Human labeling interface
- src/training_data_builder.py — Annotations to training data
- src/training_interface.py — Multi-modal training
- src/correction_interface.py — Correction logging
- src/pdf_processor.py — PDF extraction (PyMuPDF)
- src/schematic_analyzer.py — Intelligent analysis
- src/knowledge_base.py — Knowledge management
- src/storage.py — Persistent storage
- main.py — Unified CLI entry point
- scripts/train_agent.py, train_agent_with_ground_truth.py, build_database.py, catalog_pdfs.py, train_with_section.py
- Docs: AGENT_TRAINING_GUIDE.md, DATABASE_BUILDER_GUIDE.md, GROUND_TRUTH_TRAINING.md, PDF_SETUP_GUIDE.md, COPILOT_ARCHITECTURE.md, SYSTEM_OVERVIEW.md

---

## TEXT DETECTION BRANCHES

### `claude/text-detection-tool-011CUqUSmrE5todRjSmu2ozC` (119 commits) ⭐ BEST TUNED
**Purpose:** Most iterated text detection — 98.97% coverage
- ultimate_text_detector.py (744 lines) — Multi-pass OCR, quadrant zooming, Vision API cross-ref, ensemble voting, red box detection (100% on 92/92)
- ground_truth_text_validator_optimized.py (2172 lines) — Batched Vision API validation
- diagnose_filtered_boxes.py, check_filtered_vs_missed.py, analyze_missed_boxes.py, analyze_scale_overlap.py
- debug_detection_boxes.py, debug_green_boundary.py
- comprehensive_whitelist.json, glossary_whitelist.json
- Docs: DETECTION_PARAMETERS.md, PARAMETER_PROFILES.md, RUN_TEXT_VALIDATION_OPTIMIZED.md

### `remotes/origin/claude/text-detection-tool-011CUuhA2e2iuzjbA5v9EhDB` (11 commits) — SKIP (early checkpoint)
- ultimate_text_detector.py (744 lines)
- ground_truth_text_validator_optimized.py (1009 lines) — Simpler version
- Docs: RUN_TEXT_VALIDATION.md, VISUAL_OUTPUT_GUIDE.md

### `remotes/origin/claude/text-detection-tool-011CUznBcEFQFfABA3vHSBA4` (83 commits)
**Purpose:** Analytical tooling + 100% coverage on test set
- ultimate_text_detector.py (744 lines)
- ground_truth_text_validator_optimized.py (1622 lines)
- analyze_scale_overlap.py — Scale contribution analysis
- analyze_missed_boxes.py, debug_detection_boxes.py, debug_green_boundary.py
- test_red_box_detection.py, text_detector_only.py

### `remotes/origin/claude/text-detector-011CUg8Js3BjK8e3ahiYfRfV` (72 commits) ⭐ BROADEST SCOPE
**Purpose:** Full vision pipeline: text + circles + boundaries + training + agents
- ultimate_text_detector.py (713 lines)
- detect_circles_opencv.py, test_red_circles.py, tune_circles.py — Circle detection
- green_boundary_detector.py (675 lines) — Boundary detection
- optimize_red_box_detection.py (420 lines) — Auto-tuning
- train_from_annotated.py (597 lines) — Training mode
- signal_tracer.py, trace_power_path.py — Signal/power tracing
- trace/vision_tools_review_agent.py (538 lines), trace/connection_review_agent.py
- compare_agent_modes.py, view_learned_rules.py, vision_debug.py (672 lines)
- Docs: TRAINING_MODE.md, AGENT_MODES_GUIDE.md, CIRCLE_DETECTION_TEST.md

---

## SESSION FIX BRANCHES

### `claude/fix-session-freeze-01X9bjE9Tm1iCAmUGoRQHKnm` (178 commits) ⭐⭐ MOST COMPLETE
**Purpose:** Full end-to-end extraction pipeline
- Everything from 011CV5KRbdoLi1WqohnnR5hZ PLUS:
- Spatial clustering text merger (DBSCAN)
- 3-stage smart merge pipeline (spatial + smart 2-pass + orientation-specific)
- Wire detection with boundary masking and OpenCV connection tracing
- Component box detection and label-anchored rectangle extraction
- Batch system group extraction workflow
- Deduplication and database indexing
- Production-grade visualization and diagnostics
- 103 files changed, +46,065 insertions

### `claude/fix-session-freeze-011CV5KRbdoLi1WqohnnR5hZ` (151 commits)
**Purpose:** Text detection + Vision API integration
- PDF to PNG conversion (PyMuPDF)
- Google Cloud Vision API integration with batching/caching
- Text filtering, validation, whitelist system
- Red box detection and enhancement
- OCR parameter tuning
- 53 files, +11,302 insertions

### `claude/fix-session-freeze-01VZhzQFmkVHsxUoci1M41cp` (29 commits)
**Purpose:** Wire detection + component boxes (subset)
- Wire detection pipeline with boundary masking
- Component box detection (label-anchored rectangles)
- Text merge pipeline (spatial + smart)
- 28 files, +3,279 insertions

### `claude/fix-session-freeze-014D8e6JheFhYWhViimD8qXn` — SKIP (0 unique commits, in main)
### `claude/fix-session-freeze-01Q7nEsCMjxVR8V3WgLjVEzL` — SKIP (0 unique commits, in main)

---

## OTHER BRANCHES

### `claude/circler-hunter-011CUg8Js3BjK8e3ahiYfRfV` (96 commits)
**Purpose:** Ground truth validation + agent review modes
- ground_truth_text_validator.py — Validation system
- ultimate_text_detector.py — Multi-pass detection
- signal_tracer.py, trace_power_path.py
- trace/vision_tools_review_agent.py, trace/connection_review_agent.py
- Overlaps with text-detector branch

### `claude/mac-retrieval-doc-011CUZ2PJUXTfdBYtd5CZqQR` (20 commits) ⭐ BOUNDARY DETECTION
**Purpose:** Red box/circle optimization + green boundary detection
- green_boundary_detector.py (675 lines)
- optimize_red_box_detection.py (420 lines)
- 100% red box detection accuracy (92/92)

### `claude/teleport-session-011cuqusmre5-011CV12azE7CzmwK5bScQsre` (20 commits) ⭐ PERFORMANCE
**Purpose:** 6-8x faster validation, parameter profiles
- ground_truth_text_validator_optimized.py (2339 lines) — Highly optimized
- diagnose_filtered_boxes.py, analyze_missed_boxes.py, analyze_scale_overlap.py
- comprehensive_whitelist.json, glossary_whitelist.json
- Docs: DETECTION_PARAMETERS.md, PARAMETER_PROFILES.md

### `remotes/trace1/main` — SKIP (same as main)

---

## RECOMMENDED CHERRY-PICK ORDER (for new branch)

1. **fix-session-freeze ..1iCAmUGoRQHKnm** — Full pipeline base (178 commits, most complete)
2. **trace-conversational-work** — Border detection + privacy + deployment
3. **trace-crane-schematic-assistant** — Learned rules + quality scoring
4. **teleport-session** — Performance optimizations
5. **trace1/crane-trace-training** — Clean src/ architecture (if restructuring)
