import csv
import unittest

from RAG.evaluation import FOODS, benchmark_cases


class BenchmarkTests(unittest.TestCase):
    def test_unique_questions_and_disjoint_families(self):
        with FOODS.open(encoding="utf-8") as file:
            rows = list(csv.DictReader(file))
        names = {row["Product Name"] for row in rows}
        self.assertGreater(len(names), 200)
        self.assertEqual(len(rows), len({name.casefold() for name in names}))
        self.assertEqual(len(rows), len({row["fdc_id"] for row in rows}))
        questions = set()
        families = {}
        covered = set()
        for split, count in (("dev", 80), ("test", 240)):
            cases = benchmark_cases(split)
            self.assertEqual(len(cases), count)
            families[split] = set()
            for case in cases:
                self.assertTrue(case.products)
                questions.add(case.question.casefold())
                covered.update(case.products)
                families[split].update(p.split(",")[0].lower() for p in case.products)
        self.assertEqual(len(questions), 320)
        self.assertEqual(covered, names)
        self.assertTrue(families["dev"].isdisjoint(families["test"]))
