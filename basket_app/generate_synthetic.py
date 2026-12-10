from __future__ import annotations

import argparse
import csv
import random
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path


DATA_DIR = Path(__file__).resolve().parent / "data"
SOURCE = DATA_DIR / "Supermarket_dataset_PAI.csv"
OUTPUT = DATA_DIR / "Supermarket_dataset_PAI_augmented.csv"
SEED = 240202


def generate(rows_to_add: int = 200) -> dict[str, int]:
    if rows_to_add < 1:
        raise ValueError("The synthetic row count must be positive.")
    if rows_to_add > 200:
        raise ValueError("Generate no more than 200 synthetic rows in this coursework dataset.")
    with SOURCE.open("r", encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        headers = ["Member_number", "Date", "itemDescription"]
        rows = list(reader)
    original_members = {int(row["Member_number"]) for row in rows}
    synthetic_client_id = str(max(original_members) + 1)
    observed_dates = [
        datetime.strptime(row["Date"], "%d-%m-%Y").date()
        for row in rows
    ]
    first_date = min(observed_dates)
    last_date = max(observed_dates)

    basket_items: dict[tuple[int, str], set[str]] = defaultdict(set)
    for row in rows:
        item = " ".join(row["itemDescription"].split()).casefold()
        basket_items[(int(row["Member_number"]), row["Date"])].add(item)

    rng = random.Random(SEED)
    templates_by_size: dict[int, list[set[str]]] = defaultdict(list)
    for basket in basket_items.values():
        if 1 <= len(basket) <= 8:
            templates_by_size[len(basket)].append(basket)
    available_sizes = list(templates_by_size)
    basket_sizes: list[int] = []
    remaining = rows_to_add
    while remaining:
        sizes = [size for size in available_sizes if size <= remaining]
        size = rng.choices(sizes, weights=[len(templates_by_size[value]) for value in sizes], k=1)[0]
        basket_sizes.append(size)
        remaining -= size
    rng.shuffle(basket_sizes)
    days_in_range = (last_date - first_date).days + 1
    sampled_days = rng.sample(range(days_in_range), len(basket_sizes))
    dates = sorted(first_date + timedelta(days=day) for day in sampled_days)

    synthetic: list[dict[str, str]] = []
    for purchase_date, size in zip(dates, basket_sizes, strict=True):
        template = rng.choice(templates_by_size[size])
        selected = rng.sample(sorted(template), size)
        synthetic.extend(
            {
                "Member_number": synthetic_client_id,
                "Date": purchase_date.strftime("%d-%m-%Y"),
                "itemDescription": item,
                "record_source": "synthetic",
            }
            for item in selected
        )

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with OUTPUT.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=[*headers, "record_source"])
        writer.writeheader()
        writer.writerows(
            [{**row, "record_source": "original"} for row in rows] + synthetic
        )
    return {
        "original_rows": len(rows),
        "synthetic_rows": len(synthetic),
        "augmented_rows": len(rows) + len(synthetic),
        "original_members": len(original_members),
        "synthetic_client": int(synthetic_client_id),
        "synthetic_baskets": len(basket_sizes),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Append reproducible synthetic supermarket baskets.")
    parser.add_argument("--rows", type=int, default=200, help="Number of synthetic basket-item records.")
    options = parser.parse_args()
    print(generate(options.rows))

