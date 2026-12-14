"""Split engine: fixed amounts first, then percentages of what is left.

Everything is integer kobo. Percentages are basis points (1% = 100 bp) so no float
ever touches money. The engine guarantees, and is tested to guarantee:

    sum(allocations) + leftover_to_primary == gross

Rounding uses the largest-remainder method, ties broken by rule position, so the
result is deterministic and reproducible. A fixed total above the gross amount, or
percentages above 100%, is rejected instead of silently producing negative money.
"""
from dataclasses import dataclass

BP_DENOMINATOR = 10_000


class SplitConfigError(Exception):
    pass


@dataclass
class PlannedAllocation:
    rule_id: int | None
    label: str
    target_type: str
    target_id: int | None
    amount: int


def validate_rule(rule_type: str, value: int) -> None:
    if rule_type not in {"fixed", "percent"}:
        raise SplitConfigError("Rule type must be 'fixed' or 'percent'")
    if not isinstance(value, int) or value <= 0:
        raise SplitConfigError("Rule value must be a positive integer")
    if rule_type == "percent" and value > BP_DENOMINATOR:
        raise SplitConfigError("A single percentage rule cannot exceed 100%")


def plan_split(gross: int, rules: list, primary_wallet_id: int) -> tuple[list[PlannedAllocation], int]:
    """Return (allocations, leftover_to_primary_wallet) for `gross` kobo."""
    if not isinstance(gross, int) or isinstance(gross, bool) or gross <= 0:
        raise SplitConfigError("Gross amount must be a positive integer in kobo")

    ordered = sorted([r for r in rules if r.active], key=lambda r: (r.position, r.id or 0))
    plans: list[PlannedAllocation] = []
    remaining = gross

    # 1) Fixed amounts, in order.
    for rule in ordered:
        if rule.rule_type != "fixed":
            continue
        if rule.value > remaining:
            raise SplitConfigError(
                f"Fixed rule '{rule.label}' ({rule.value} kobo) exceeds the {remaining} kobo still available"
            )
        plans.append(PlannedAllocation(rule.id, rule.label, rule.target_type,
                                       rule.wallet_id or rule.beneficiary_id, rule.value))
        remaining -= rule.value

    # 2) Percentages of the remainder.
    pct_rules = [r for r in ordered if r.rule_type == "percent"]
    bp_total = sum(r.value for r in pct_rules)
    if bp_total > BP_DENOMINATOR:
        raise SplitConfigError(f"Percentage rules total {bp_total / 100:.2f}%, which exceeds 100%")

    if pct_rules and remaining > 0:
        target_total = (remaining * bp_total) // BP_DENOMINATOR
        floors, remainders = [], []
        for rule in pct_rules:
            numerator = remaining * rule.value
            floors.append(numerator // BP_DENOMINATOR)
            remainders.append(numerator % BP_DENOMINATOR)

        to_distribute = target_total - sum(floors)
        order = sorted(range(len(pct_rules)), key=lambda i: (-remainders[i], pct_rules[i].position, i))
        for i in range(to_distribute):
            floors[order[i % len(order)]] += 1

        for rule, amount in zip(pct_rules, floors):
            if amount <= 0:
                continue
            plans.append(PlannedAllocation(rule.id, rule.label, rule.target_type,
                                           rule.wallet_id or rule.beneficiary_id, amount))
        remaining -= target_total

    # 3) Whatever is left stays in the primary wallet.
    return plans, remaining


def describe(value: int, rule_type: str) -> str:
    return f"{value / 100:.2f}%" if rule_type == "percent" else f"NGN {value / 100:,.2f}"
