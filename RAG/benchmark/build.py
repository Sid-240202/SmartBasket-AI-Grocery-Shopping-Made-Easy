"""Run with the USDA SR Legacy CSV archive path as the argument."""
import csv
import random
import re
import sys
from collections import defaultdict
from io import TextIOWrapper
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parent
if not __package__:
    sys.path.insert(0, str(ROOT.parents[1]))

from RAG.rag_eval_prompt import ATTRIBUTE_QUESTIONS, FAMILY_QUESTION


def read_table(archive, name):
    path = next(p for p in archive.namelist() if Path(p).name == name)
    with archive.open(path) as source:
        yield from csv.DictReader(TextIOWrapper(source, encoding="utf-8-sig"))


def build(path):
    rng = random.Random(417)
    groups = defaultdict(list)
    seen = set()
    with ZipFile(path) as archive:
        categories = {r["id"]: r["description"] for r in read_table(archive, "food_category.csv")}
        for row in read_table(archive, "food.csv"):
            name = " ".join(row["description"].split())
            key = re.sub(r"[^a-z0-9]", "", name.lower())
            if key in seen or len(name) > 95 or "," not in name:
                continue
            seen.add(key)
            family, *attributes = [s.strip().lower() for s in name.split(",")]
            if len(family) >= 3:
                groups[family].append((row["fdc_id"], name, categories[row["food_category_id"]], attributes))

    families = [f for f in groups if len(groups[f]) >= 3]
    rng.shuffle(families)
    products, queries = [], []
    for family in families:
        items = rng.sample(groups[family], min(len(groups[family]), rng.randint(3, 6)))
        matches = defaultdict(set)
        for uid, _, _, attrs in items:
            for attr in attrs:
                if 3 <= len(attr) <= 32 and attr[0].isalpha() and attr.count("(") == attr.count(")"):
                    matches[attr].add(uid)
        options = [a for a in matches if len(matches[a]) < len(items)]
        if not options:
            continue
        split = "dev" if len(queries) < 80 else "test"
        products.extend(item[:3] for item in items)
        queries.append((split, FAMILY_QUESTION.format(family=family), {i[0] for i in items}))
        attr = rng.choice(options)
        question = rng.choice(ATTRIBUTE_QUESTIONS)
        queries.append((split, question.format(f=family, a=attr), matches[attr]))
        if len(queries) == 320:
            break
    assert len(queries) == 320
    rng.shuffle(products)
    with (ROOT / "foods.csv").open("w", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(["fdc_id", "Product Name", "Category"])
        writer.writerows(products)
    with (ROOT / "relevance.csv").open("w", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(["split", "question", *(p[0] for p in products)])
        for split, question, ids in queries:
            writer.writerow([split, question, *(int(p[0] in ids) for p in products)])


if __name__ == "__main__":
    build(sys.argv[1])
