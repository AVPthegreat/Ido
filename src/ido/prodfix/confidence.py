"""Confidence score for a production fix: concrete signals, fixed weights.

Every weighted signal is a fact Ido measured itself. The fix model's own
rating is RECORDED (audit, PR table) but has weight 0: a model that says
"I'm sure" must not be able to lift a fix over the threshold. Weights (sum to
1.0; docs/prodfix.md "Confidence"):

  signal              weight  value
  regression_proven    0.40   1 if the generated test FAILED before the fix
                              (with the production error type in its output)
                              and PASSED after it, each run on a fresh copy
                              of the repository, else 0
  existing_tests       0.15   1 if the repo's own test command passed after
                              the fix; 0 if it failed OR no command is set
  verifier_agrees      0.15   1 if an independent verifier call agrees the fix
                              addresses the root cause, else 0
  small_fix            0.10   1 at <= 20 changed lines (fix + regression test),
                              falling linearly to 0 at 80
  frames_only          0.10   1 if the fix touches only files in the stack trace
  no_risky_paths       0.10   1 if no touched path is risky (migrations, auth,
                              payments, config)
  model_self_rating    0.00   the fix model's own confidence: shown, not counted

Consequences, by construction:
  - without a proven regression test the score is at most 0.60;
  - without the repo's tests or without the verifier it is at most 0.85;
  so the default 0.90 threshold needs: proof + repo tests + verifier, and
  then most of small/frames/risk. frames_only and no_risky_paths are ALSO
  hard merge gates (ido.prodfix.policy), so the score never decides them
  alone. These weights are priors, not yet fitted: every decision stores its
  signal vector in the audit log so they can be calibrated against what
  humans later revert (docs/prodfix.md).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

WEIGHTS: dict[str, float] = {
    "regression_proven": 0.40,
    "existing_tests": 0.15,
    "verifier_agrees": 0.15,
    "small_fix": 0.10,
    "frames_only": 0.10,
    "no_risky_paths": 0.10,
    "model_self_rating": 0.0,  # recorded only: the model cannot raise its own score
}

SMALL_FULL = 20  # changed lines (fix + test) that still count as fully "small"
SMALL_ZERO = 80  # changed lines at which "small" reaches 0


@dataclass(frozen=True)
class Signals:
    regression_proven: bool
    existing_tests_passed: bool
    verifier_agrees: bool
    changed_lines: int
    frames_only: bool
    risky_paths: tuple[str, ...]
    model_confidence: float

    def to_dict(self) -> dict:
        d = asdict(self)
        d["risky_paths"] = list(self.risky_paths)
        return d


def small_fix_value(changed_lines: int) -> float:
    if changed_lines <= SMALL_FULL:
        return 1.0
    if changed_lines >= SMALL_ZERO:
        return 0.0
    return (SMALL_ZERO - changed_lines) / (SMALL_ZERO - SMALL_FULL)


def components(s: Signals) -> dict[str, float]:
    """Each signal's value in 0..1 (before weighting)."""
    return {
        "regression_proven": 1.0 if s.regression_proven else 0.0,
        "existing_tests": 1.0 if s.existing_tests_passed else 0.0,
        "verifier_agrees": 1.0 if s.verifier_agrees else 0.0,
        "small_fix": small_fix_value(s.changed_lines),
        "frames_only": 1.0 if s.frames_only else 0.0,
        "no_risky_paths": 0.0 if s.risky_paths else 1.0,
        "model_self_rating": min(1.0, max(0.0, float(s.model_confidence))),
    }


def score(s: Signals) -> float:
    total = sum(WEIGHTS[k] * v for k, v in components(s).items())
    return round(min(1.0, max(0.0, total)), 4)


def explain(s: Signals) -> list[str]:
    """One markdown table row per signal: what was measured and what it added."""
    rows = []
    for key, value in components(s).items():
        rows.append(f"| {key} | {value:.2f} | {WEIGHTS[key]:.2f} | {WEIGHTS[key] * value:.3f} |")
    return rows
