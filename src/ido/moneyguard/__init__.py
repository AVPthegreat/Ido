"""Money and data-loss guard (APPROVAL.md P0-3), off unless IDO_MONEYGUARD_ENABLED=true.

- `rules`: the line-rule engine over `static_analysis/rules/money/moneyguard.yml`
- `guard`: runs the rules on a PR, returns StaticFindings + a MoneyRisk level
- `model`: the focused model pass (the "money" specialist / reviewer addendum)
- `eval`: the labelled eval runner (eval/datasets/moneyguard)
"""

from ido.moneyguard.guard import MoneyGuardResult, MoneyRisk, run_moneyguard

__all__ = ["MoneyGuardResult", "MoneyRisk", "run_moneyguard"]
