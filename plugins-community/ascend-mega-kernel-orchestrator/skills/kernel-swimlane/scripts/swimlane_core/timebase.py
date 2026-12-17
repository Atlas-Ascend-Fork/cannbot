# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Exact schedule arithmetic and conversion at the Chrome Trace boundary."""

from decimal import Decimal, InvalidOperation, localcontext
from fractions import Fraction


def number(value, where, *, positive=False):
    if type(value) not in (int, float, Decimal, Fraction):
        raise ValueError(f"{where}: expected a number")
    try:
        amount = Fraction(str(value))
    except ValueError:
        raise ValueError(f"{where}: expected a finite number") from None
    if amount < 0 or (positive and amount == 0):
        raise ValueError(
            f"{where}: expected a {'positive' if positive else 'non-negative'} number"
        )
    return amount


def json_number(value):
    return int(value) if value.denominator == 1 else float(value)


def fraction_literal(value):
    denominator = value.denominator
    for divisor in (2, 5):
        while denominator % divisor == 0:
            denominator //= divisor
    if denominator != 1:
        return repr(float(value))
    with localcontext() as context:
        context.prec = len(str(abs(value.numerator))) + len(str(value.denominator)) * 4
        return str(Decimal(value.numerator) / Decimal(value.denominator))


def freq(value, where):
    return number(value, where, positive=True)


def cost_number(value, where, *, positive=False):
    """Accept exact decimal strings from cost producers without changing their spelling."""
    if isinstance(value, str):
        try:
            value = Decimal(value)
        except InvalidOperation:
            raise ValueError(f"{where}: expected a decimal cost") from None
    return number(value, where, positive=positive)


def to_cycles(value, unit, reference_mhz, source_mhz=None, *, where="time"):
    amount = number(value, where)
    reference = freq(reference_mhz, f"{where}.reference_frequency_mhz")
    if unit in ("us", "µs", "μs"):
        return amount * reference
    if unit in ("cycle", "cycles"):
        return amount * reference / freq(source_mhz, f"{where}.source_frequency_mhz")
    raise ValueError(f"{where}: unknown source unit {unit!r}")


def same_time(value, expected):
    # Recurring fractions may round-trip through a JSON float.
    return abs(value - expected) <= max(value, expected) / 10**12


def service_duration(cost, plan, where):
    """Return the raw service price in the plan clock, never ticks or a window."""
    estimated = plan.get("clock") in ("estimated_cycles", "estimated_us")
    priced = cost.get("scope") == "service" and cost.get("evidence") in (
        "analytical",
        "calibrated",
    )
    if (
        not estimated
        or not priced
        or not {"source_value", "source_unit"} <= cost.keys()
    ):
        return None
    reference = freq(plan.get("reference_frequency_mhz"), "reference_frequency_mhz")
    source = cost.get("source_frequency_mhz")
    if source is not None:
        source = cost_number(source, f"{where}.source_frequency_mhz", positive=True)
    amount = to_cycles(
        cost_number(cost["source_value"], f"{where}.source_value"),
        cost["source_unit"],
        reference,
        source,
        where=where,
    )
    if "service_cycles" in cost:
        claimed = cost_number(cost["service_cycles"], f"{where}.service_cycles")
        if not same_time(claimed, amount):
            raise ValueError(f"{where}.service_cycles: disagrees with the source cost")
    return amount if plan["clock"] == "estimated_cycles" else amount / reference


def trace_us(value, clock, reference_mhz=None):
    return value / reference_mhz if clock == "estimated_cycles" else value


def perfetto_duration(start, end):
    """Keep an X slice's imported end on the shared absolute ns boundary."""

    def ns(value):
        return int(value * 1000 + Fraction(1, 2))

    delta = ns(end) - ns(start)
    return end - start if delta == ns(end - start) else Fraction(delta, 1000)


def flow_point(start, end, *, departure):
    """Use a point inside a slice, including slices shorter than a nanosecond."""
    delta = min((end - start) / 2, Fraction(1, 1000))
    return end - delta if departure else start + delta
