from __future__ import annotations

import csv
import math
import random
from dataclasses import dataclass
from pathlib import Path
from statistics import NormalDist
from typing import Iterable


BASE_DIR = Path(__file__).resolve().parent
OUTPUT_CSV = BASE_DIR / "quant_analysis_results.csv"
TARGET_SERVICE_LEVEL = 0.95


@dataclass(frozen=True)
class Scenario:
    name: str
    sailing_reduction: float
    blank_sailing_prob: float


@dataclass(frozen=True)
class Sku:
    name: str
    category: str
    daily_demand_mean: float
    daily_demand_std: float
    initial_inventory: int
    reorder_point: int
    reorder_qty: int
    price: float
    unit_cost: float
    ocean_freight: float
    air_freight: float
    lost_sales_factor: float
    emergency_price_premium: float


@dataclass
class SimulationResult:
    scenario: str
    sku: str
    category: str
    stockout_probability: float
    expected_lost_units: float
    expected_lost_margin: float
    average_fill_rate: float
    average_lead_time_days: float
    p95_lead_time_days: float
    target_service_level: float
    recommended_safety_stock: float
    recommended_reorder_point: float
    reorder_point_gap: float
    reorder_point_change_needed: float
    break_even_elasticity: float | None
    expedite_is_economic_at_elasticity_1_5: bool | None


SCENARIOS = [
    Scenario("Baseline", sailing_reduction=0.00, blank_sailing_prob=0.06),
    Scenario("Reduced Sailings 15%", sailing_reduction=0.15, blank_sailing_prob=0.18),
    Scenario("Reduced Sailings 20%", sailing_reduction=0.20, blank_sailing_prob=0.24),
]


SKUS = [
    Sku(
        name="Alder Accent Chair",
        category="Accent Chairs",
        daily_demand_mean=6.0,
        daily_demand_std=2.2,
        initial_inventory=420,
        reorder_point=290,
        reorder_qty=310,
        price=349.0,
        unit_cost=205.0,
        ocean_freight=24.0,
        air_freight=110.0,
        lost_sales_factor=0.82,
        emergency_price_premium=0.20,
    ),
    Sku(
        name="Harbor Nightstand",
        category="Bedroom Furniture",
        daily_demand_mean=8.5,
        daily_demand_std=2.8,
        initial_inventory=610,
        reorder_point=420,
        reorder_qty=440,
        price=279.0,
        unit_cost=160.0,
        ocean_freight=19.0,
        air_freight=88.0,
        lost_sales_factor=0.85,
        emergency_price_premium=0.18,
    ),
    Sku(
        name="Benton Bookshelf",
        category="Living Room Furniture",
        daily_demand_mean=4.2,
        daily_demand_std=1.7,
        initial_inventory=320,
        reorder_point=215,
        reorder_qty=235,
        price=425.0,
        unit_cost=250.0,
        ocean_freight=32.0,
        air_freight=145.0,
        lost_sales_factor=0.78,
        emergency_price_premium=0.22,
    ),
]


def sample_daily_demand(rng: random.Random, sku: Sku) -> int:
    demand = rng.gauss(sku.daily_demand_mean, sku.daily_demand_std)
    return max(0, round(demand))


def sample_lead_time_days(rng: random.Random, scenario: Scenario) -> int:
    supplier_ready = max(2.0, rng.gauss(6.0, 1.0))
    wait_for_sailing = rng.triangular(1.0, 7.0, 3.5)
    if rng.random() < scenario.blank_sailing_prob:
        wait_for_sailing += 7.0
    if rng.random() < max(0.0, scenario.blank_sailing_prob - 0.08):
        wait_for_sailing += 7.0
    ocean_transit = max(12.0, rng.gauss(24.0, 3.0))
    port_dwell = max(2.0, rng.gauss(5.0, 1.5))
    domestic_delivery = max(2.0, rng.gauss(4.0, 1.0))
    total = supplier_ready + wait_for_sailing + ocean_transit + port_dwell + domestic_delivery
    return max(1, math.ceil(total))


def percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(q * len(ordered)) - 1))
    return ordered[index]


def standard_deviation(values: list[float]) -> float:
    if len(values) < 2:
        return 0.0
    mean = sum(values) / len(values)
    variance = sum((value - mean) ** 2 for value in values) / (len(values) - 1)
    return math.sqrt(max(0.0, variance))


def recommended_reorder_point(sku: Sku, average_lead_time: float, lead_time_std: float) -> tuple[float, float]:
    z_value = NormalDist().inv_cdf(TARGET_SERVICE_LEVEL)
    demand_during_lead_time_std = math.sqrt(
        average_lead_time * (sku.daily_demand_std ** 2)
        + (sku.daily_demand_mean ** 2) * (lead_time_std ** 2)
    )
    safety_stock = z_value * demand_during_lead_time_std
    reorder_point = sku.daily_demand_mean * average_lead_time + safety_stock
    return safety_stock, reorder_point


def break_even_elasticity(sku: Sku, stockout_probability: float) -> float | None:
    numerator = (
        sku.price * (1.0 + sku.emergency_price_premium)
        - sku.unit_cost
        - sku.air_freight
    )
    denominator = stockout_probability * sku.lost_sales_factor * (
        sku.price - sku.unit_cost - sku.ocean_freight
    )
    if numerator <= 0 or denominator <= 0:
        return None
    return math.log(numerator / denominator) / math.log(1.0 + sku.emergency_price_premium)


def expedite_value_at_elasticity(sku: Sku, stockout_probability: float, elasticity: float) -> bool | None:
    if stockout_probability <= 0:
        return False
    expedited_margin = ((1.0 + sku.emergency_price_premium) ** (-elasticity)) * (
        sku.price * (1.0 + sku.emergency_price_premium) - sku.unit_cost - sku.air_freight
    )
    lost_sale_margin = stockout_probability * sku.lost_sales_factor * (
        sku.price - sku.unit_cost - sku.ocean_freight
    )
    if expedited_margin <= 0 and lost_sale_margin <= 0:
        return None
    return expedited_margin > lost_sale_margin


def simulate_sku(
    sku: Sku,
    scenario: Scenario,
    *,
    horizon_days: int = 90,
    trials: int = 10000,
    seed: int = 42,
) -> SimulationResult:
    rng = random.Random(seed)
    stockout_trials = 0
    total_lost_units = 0.0
    total_lost_margin = 0.0
    total_fill_rate = 0.0
    sampled_lead_times: list[float] = []

    for _ in range(trials):
        on_hand = sku.initial_inventory
        inbound_orders: list[tuple[int, int]] = []
        had_stockout = False
        trial_lost_units = 0
        trial_total_demand = 0

        for day in range(horizon_days):
            arrivals = [qty for arrival_day, qty in inbound_orders if arrival_day == day]
            if arrivals:
                on_hand += sum(arrivals)
            inbound_orders = [order for order in inbound_orders if order[0] != day]

            demand = sample_daily_demand(rng, sku)
            trial_total_demand += demand
            fulfilled = min(on_hand, demand)
            lost_units = demand - fulfilled
            on_hand -= fulfilled

            if lost_units > 0:
                had_stockout = True
                trial_lost_units += lost_units

            inventory_position = on_hand + sum(qty for _, qty in inbound_orders)
            if inventory_position <= sku.reorder_point:
                lead_time = sample_lead_time_days(rng, scenario)
                sampled_lead_times.append(float(lead_time))
                inbound_orders.append((day + lead_time, sku.reorder_qty))

        if had_stockout:
            stockout_trials += 1

        total_lost_units += trial_lost_units
        total_lost_margin += trial_lost_units * (sku.price - sku.unit_cost - sku.ocean_freight) * sku.lost_sales_factor
        if trial_total_demand > 0:
            total_fill_rate += 1.0 - (trial_lost_units / trial_total_demand)
        else:
            total_fill_rate += 1.0

    stockout_probability = stockout_trials / trials
    average_lead_time = sum(sampled_lead_times) / len(sampled_lead_times) if sampled_lead_times else 0.0
    lead_time_std = standard_deviation(sampled_lead_times)
    p95_lead_time = percentile(sampled_lead_times, 0.95)
    safety_stock, implied_reorder_point = recommended_reorder_point(sku, average_lead_time, lead_time_std)
    reorder_point_gap = sku.reorder_point - implied_reorder_point
    reorder_point_change_needed = implied_reorder_point - sku.reorder_point
    elasticity = break_even_elasticity(sku, stockout_probability)

    return SimulationResult(
        scenario=scenario.name,
        sku=sku.name,
        category=sku.category,
        stockout_probability=stockout_probability,
        expected_lost_units=total_lost_units / trials,
        expected_lost_margin=total_lost_margin / trials,
        average_fill_rate=total_fill_rate / trials,
        average_lead_time_days=average_lead_time,
        p95_lead_time_days=p95_lead_time,
        target_service_level=TARGET_SERVICE_LEVEL,
        recommended_safety_stock=safety_stock,
        recommended_reorder_point=implied_reorder_point,
        reorder_point_gap=reorder_point_gap,
        reorder_point_change_needed=reorder_point_change_needed,
        break_even_elasticity=elasticity,
        expedite_is_economic_at_elasticity_1_5=expedite_value_at_elasticity(sku, stockout_probability, 1.5),
    )


def write_results(results: Iterable[SimulationResult]) -> None:
    rows = []
    for result in results:
        rows.append(
            {
                "scenario": result.scenario,
                "sku": result.sku,
                "category": result.category,
                "stockout_probability": f"{result.stockout_probability:.4f}",
                "expected_lost_units": f"{result.expected_lost_units:.2f}",
                "expected_lost_margin": f"{result.expected_lost_margin:.2f}",
                "average_fill_rate": f"{result.average_fill_rate:.4f}",
                "average_lead_time_days": f"{result.average_lead_time_days:.2f}",
                "p95_lead_time_days": f"{result.p95_lead_time_days:.2f}",
                "target_service_level": f"{result.target_service_level:.2f}",
                "recommended_safety_stock": f"{result.recommended_safety_stock:.2f}",
                "recommended_reorder_point": f"{result.recommended_reorder_point:.2f}",
                "reorder_point_gap": f"{result.reorder_point_gap:.2f}",
                "reorder_point_change_needed": f"{result.reorder_point_change_needed:.2f}",
                "break_even_elasticity": "" if result.break_even_elasticity is None else f"{result.break_even_elasticity:.2f}",
                "expedite_economic_at_elasticity_1_5": "" if result.expedite_is_economic_at_elasticity_1_5 is None else str(result.expedite_is_economic_at_elasticity_1_5),
            }
        )

    with OUTPUT_CSV.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def print_summary(results: Iterable[SimulationResult]) -> None:
    print("Wayfair Ocean Freight Quant Analysis")
    print("=" * 40)
    current_scenario = None
    for result in results:
        if result.scenario != current_scenario:
            current_scenario = result.scenario
            print(f"\nScenario: {current_scenario}")
        print(
            f"- {result.sku}: stockout={result.stockout_probability:.1%}, "
            f"lost_margin=${result.expected_lost_margin:,.0f}, "
            f"avg_lead_time={result.average_lead_time_days:.1f}d, "
            f"p95_lead_time={result.p95_lead_time_days:.0f}d, "
            f"recommended_rop={result.recommended_reorder_point:.0f}"
        )


def main() -> None:
    results: list[SimulationResult] = []
    for scenario_index, scenario in enumerate(SCENARIOS):
        for sku_index, sku in enumerate(SKUS):
            results.append(
                simulate_sku(
                    sku,
                    scenario,
                    seed=10_000 + scenario_index * 100 + sku_index,
                )
            )
    write_results(results)
    print_summary(results)
    print(f"\nDetailed results written to: {OUTPUT_CSV}")


if __name__ == "__main__":
    main()