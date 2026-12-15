"""Task dispatch glue (Claude, 2026-12-15): one decision path from a task to a resource, built from the pieces that
already exist (router_lab ranking, #317 planner vocabulary, cost-gate tiers, server pressure). Isolated and unconnected:
it decides and records, it never sends a call, spends money or approves anything."""
