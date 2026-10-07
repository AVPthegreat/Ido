# Eval datasets

## fixtures/
Recorded real webhook payloads + fake LLM responses. Used by integration tests
(Level 0 evaluation) and by Phase 1 development. Recording guide lands in
Phase 1; 3 real `pull_request` payloads are the first target.

## tiny/ (Phase 3)
Toy repos with planted bugs + a manifest of ground-truth findings.
Not built yet — see DEVELOPMENT_PLAN.md §13.
