import unittest

from app.services.selector import calculate_bloom_distribution, select_blueprint_questions


def question(qid, status="APPROVED", topic="Algebra", bloom="Apply"):
    return {
        "question_id": qid,
        "classification_status": status,
        "topic": topic,
        "bloom_level": bloom,
    }


class BlueprintSelectionTests(unittest.TestCase):
    def test_weighted_automatic_distribution_handles_remainders_and_exact_total(self):
        bank = [question(f"{level}-{index}", bloom=level)
                for level in ("Remember", "Understand", "Apply", "Analyze", "Evaluate", "Create")
                for index in range(20)]
        for total in (1, 7, 30, 31):
            distribution = calculate_bloom_distribution(bank, total)
            self.assertEqual(sum(distribution.values()), total)
            self.assertTrue(all(isinstance(value, int) for value in distribution.values()))
        self.assertGreater(calculate_bloom_distribution(bank, 30)["Apply"],
                           calculate_bloom_distribution(bank, 30)["Remember"])

    def test_automatic_distribution_caps_supply_and_redistributes_shortage(self):
        bank = [question("only-remember", bloom="Remember")] + [
            question(f"apply-{index}", bloom="Apply") for index in range(5)
        ]
        distribution = calculate_bloom_distribution(bank, 5)
        self.assertEqual(sum(distribution.values()), 5)
        self.assertEqual(distribution["Remember"], 1)
        self.assertEqual(distribution["Apply"], 4)

    def test_automatic_distribution_reports_approved_bank_shortage(self):
        with self.assertRaisesRegex(ValueError, "Only 1 distinct approved, classified questions.*2 requested"):
            calculate_bloom_distribution([question("one")], 2)

    def test_auto_selected_questions_match_calculated_distribution(self):
        bank = [question(f"{level}-{index}", bloom=level)
                for level in ("Remember", "Understand", "Apply", "Analyze", "Evaluate", "Create")
                for index in range(8)]
        distribution = calculate_bloom_distribution(bank, 13)
        chosen = select_blueprint_questions(bank, {
            "number_of_questions": 13,
            "bloom_distribution": distribution,
        })
        actual = {level: sum(q["bloom_level"] == level for q in chosen)
                  for level in ("Remember", "Understand", "Apply", "Analyze", "Evaluate", "Create")}
        self.assertEqual(actual, distribution)
        self.assertEqual(len(chosen), 13)
        self.assertEqual(len({q["question_id"] for q in chosen}), 13)

    def test_topic_and_bloom_targets_select_distinct_approved_questions(self):
        bank = [
            question("a", bloom="Apply"), question("b", bloom="Analyze"),
            question("c", topic="Geometry", bloom="Apply"),
            question("held", status="HELD", bloom="Apply"),
        ]
        chosen = select_blueprint_questions(bank, {
            "number_of_questions": 2,
            "topics": ["Algebra"],
            "bloom_distribution": {"Apply": 1, "Analyze": 1},
        })
        self.assertEqual({q["question_id"] for q in chosen}, {"a", "b"})
        self.assertEqual(len({q["question_id"] for q in chosen}), 2)
        self.assertTrue(all(q["classification_status"] == "APPROVED" for q in chosen))

    def test_held_questions_do_not_satisfy_bloom_shortage(self):
        with self.assertRaisesRegex(ValueError, "Insufficient approved questions"):
            select_blueprint_questions(
                [question("held", status="HELD")],
                {"number_of_questions": 1, "bloom_distribution": {"Apply": 1}},
            )

    def test_shortage_explains_topic_bloom_and_review_status_counts(self):
        questions = [
            question("held-1", status="HELD", topic=None, bloom=None),
            question("other", topic="Geometry", bloom="Apply"),
        ]
        with self.assertRaisesRegex(ValueError, "Insufficient approved questions") as caught:
            select_blueprint_questions(questions, {
                "number_of_questions": 1, "topics": ["Algebra"],
                "bloom_distribution": {"Remember": 1},
            })
        message = str(caught.exception)
        self.assertIn("Topics requested: Algebra", message)
        self.assertIn("HELD=1", message)
        self.assertIn("Whole-bank counts by topic/status: Geometry/APPROVED=1, Unspecified/HELD=1", message)
        self.assertIn("Approved counts by topic/Bloom: Geometry/Apply=1", message)

    def test_duplicate_question_ids_are_not_selected_twice(self):
        with self.assertRaisesRegex(ValueError, "distinct approved, classified questions"):
            select_blueprint_questions(
                [question("same"), question("same")],
                {"number_of_questions": 2},
            )


if __name__ == "__main__":
    unittest.main()
