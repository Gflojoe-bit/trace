# Archived surface scripts

Legacy CLI / entry-point / prototype scripts that predate the current
`trace/` module. Kept for reference — none are used by production code.

| File                         | What it was                                  |
|------------------------------|----------------------------------------------|
| `trace_cli.py`               | Old top-level CLI for training + tracing    |
| `trace_cli_legacy.py`        | Even older CLI variant                       |
| `demo_trace.py`              | Demo / sanity-check entry point              |
| `trace_from_seed_locked.py`  | Early fork of trace_from_seed with locked    |
|                              | sensors. Logic now in `trace/trace_from_seed`|
| `inline_blade_test.py`       | Prototype used while developing blade rule   |
| `deep_connection_mapper.py`  | Pre-tracer connection-graph attempt          |
| `import_oct23_training.py`   | One-off import of Oct 23 training data       |
| `manual_index.py`            | Manual PDF indexing CLI                      |

If you need any of these again, read them and port the relevant bits
into `trace/` as a fresh module — most are out of date with current
templates, sensors, or CSV schema.
