import pytest

from app.splits import SplitConfigError, plan_split


class Rule:
    def __init__(self, id, label, rule_type, value, wallet_id=1, beneficiary_id=None,
                 position=0, active=True, target_type="wallet"):
        self.id = id
        self.label = label
        self.rule_type = rule_type
        self.value = value
        self.wallet_id = wallet_id
        self.beneficiary_id = beneficiary_id
        self.target_type = target_type
        self.position = position
        self.active = active


def total(plans, leftover):
    return sum(p.amount for p in plans) + leftover


def test_percentage_split_is_exact():
    rules = [Rule(1, "Rent", "percent", 5_000, wallet_id=2, position=1),
             Rule(2, "Savings", "percent", 3_000, wallet_id=3, position=2)]
    plans, leftover = plan_split(1_000_000, rules, primary_wallet_id=1)
    amounts = {p.label: p.amount for p in plans}
    assert amounts["Rent"] == 500_000
    assert amounts["Savings"] == 300_000
    assert leftover == 200_000
    assert total(plans, leftover) == 1_000_000


def test_fixed_runs_before_percentage():
    rules = [Rule(1, "Rent", "fixed", 200_000, wallet_id=2, position=1),
             Rule(2, "Savings", "percent", 5_000, wallet_id=3, position=2)]
    plans, leftover = plan_split(1_000_000, rules, primary_wallet_id=1)
    amounts = {p.label: p.amount for p in plans}
    assert amounts["Rent"] == 200_000
    assert amounts["Savings"] == 400_000  # 50% of the 800,000 that remained
    assert leftover == 400_000


def test_rounding_never_loses_or_invents_kobo():
    # 3 x 33.33% of 100 kobo cannot be represented exactly.
    rules = [Rule(i, f"P{i}", "percent", 3_333, wallet_id=i + 2, position=i) for i in range(1, 4)]
    plans, leftover = plan_split(100, rules, primary_wallet_id=1)
    assert total(plans, leftover) == 100
    assert sum(p.amount for p in plans) == 99  # 99.99 kobo -> 99 allocated
    assert leftover == 1


def test_largest_remainder_is_deterministic_and_fair():
    rules = [Rule(1, "A", "percent", 3_333, wallet_id=2, position=1),
             Rule(2, "B", "percent", 3_333, wallet_id=3, position=2),
             Rule(3, "C", "percent", 3_334, wallet_id=4, position=3)]
    first, left = plan_split(1_000, rules, primary_wallet_id=1)
    second, left2 = plan_split(1_000, rules, primary_wallet_id=1)
    assert [(p.label, p.amount) for p in first] == [(p.label, p.amount) for p in second]
    assert sum(p.amount for p in first) + left == 1_000
    assert max(p.amount for p in first) - min(p.amount for p in first) <= 1


def test_fixed_above_gross_is_rejected():
    rules = [Rule(1, "Rent", "fixed", 500_000, wallet_id=2)]
    with pytest.raises(SplitConfigError):
        plan_split(100_000, rules, primary_wallet_id=1)


def test_percentages_above_100_are_rejected():
    rules = [Rule(1, "A", "percent", 6_000, wallet_id=2, position=1),
             Rule(2, "B", "percent", 5_000, wallet_id=3, position=2)]
    with pytest.raises(SplitConfigError):
        plan_split(100_000, rules, primary_wallet_id=1)


def test_hundred_percent_leaves_nothing():
    rules = [Rule(1, "All", "percent", 10_000, wallet_id=2)]
    plans, leftover = plan_split(123_457, rules, primary_wallet_id=1)
    assert plans[0].amount == 123_457
    assert leftover == 0


def test_inactive_rules_are_ignored():
    rules = [Rule(1, "Off", "percent", 5_000, wallet_id=2, active=False),
             Rule(2, "On", "fixed", 10_000, wallet_id=3, position=2)]
    plans, leftover = plan_split(100_000, rules, primary_wallet_id=1)
    assert [p.label for p in plans] == ["On"]
    assert leftover == 90_000


@pytest.mark.parametrize("gross", [0, -5, 1.5])
def test_invalid_gross_rejected(gross):
    with pytest.raises(SplitConfigError):
        plan_split(gross, [], primary_wallet_id=1)


def test_one_kobo_salary_still_reconciles():
    rules = [Rule(1, "Rent", "percent", 5_000, wallet_id=2)]
    plans, leftover = plan_split(1, rules, primary_wallet_id=1)
    assert total(plans, leftover) == 1
