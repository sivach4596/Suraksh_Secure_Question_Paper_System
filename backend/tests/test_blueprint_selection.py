import unittest
from random import Random

from app.services.selector import (
    get_question_availability,
    select_questions,
    select_standard_questions,
)


def make_question(qid, text=None, topic="Algorithms"):
    return {
        "question_id": qid,
        "source_number": 1,
        "text": text if text is not None else f"Extracted question {qid}.",
        "topic": topic,
    }


class QuestionSelectionTests(unittest.TestCase):
    def test_selects_exact_count_without_duplicates(self):
        bank = [make_question(f"q-{i}") for i in range(10)]
        chosen = select_standard_questions(bank, {"number_of_questions": 6}, rng=Random(42))
        self.assertEqual(len(chosen), 6)
        self.assertEqual(len({q["question_id"] for q in chosen}), 6)

    def test_excludes_duplicate_empty_and_invalid_records(self):
        bank = [
            make_question("q-1", text="Valid question 1"),
            make_question("q-1", text="Duplicate ID should collapse"),
            make_question("q-2", text="   "),
            make_question("q-3", text=""),
            {"question_id": "q-4", "text": None},
            make_question("q-5", text="Valid question 2"),
        ]
        avail = get_question_availability(bank)
        self.assertEqual(avail["total_extracted"], 2)
        self.assertEqual(avail["available_count"], 2)
        chosen = select_standard_questions(bank, {"number_of_questions": 2}, rng=Random(1))
        self.assertEqual({q["question_id"] for q in chosen}, {"q-1", "q-5"})

    def test_topic_filtering_and_shortage_handling(self):
        bank = [
            make_question("a-1", topic="Algebra"),
            make_question("a-2", topic="Algebra"),
            make_question("g-1", topic="Geometry"),
        ]
        avail = get_question_availability(bank, topics=["Algebra"])
        self.assertEqual(avail["available_count"], 2)
        self.assertEqual(avail["topics"], ["Algebra", "Geometry"])

        with self.assertRaisesRegex(ValueError, "Only 2 distinct"):
            select_standard_questions(bank, {"number_of_questions": 3, "topics": ["Algebra"]})

        partial = select_standard_questions(
            bank,
            {"number_of_questions": 5, "topics": ["Algebra"], "allow_partial": True},
            rng=Random(7),
        )
        self.assertEqual(len(partial), 2)
        self.assertEqual({q["topic"] for q in partial}, {"Algebra"})

    def test_manual_selected_question_ids_respected_and_filled(self):
        bank = [make_question(f"q-{i}") for i in range(5)]
        chosen = select_standard_questions(
            bank,
            {"number_of_questions": 3, "selected_question_ids": ["q-0", "q-4"]},
            rng=Random(3),
        )
        ids = {q["question_id"] for q in chosen}
        self.assertEqual(len(ids), 3)
        self.assertTrue({"q-0", "q-4"}.issubset(ids))

    def test_select_questions_rejects_invalid_counts(self):
        with self.assertRaises(ValueError):
            select_questions(["q1", "q2"], 0)
        with self.assertRaises(ValueError):
            select_questions(["q1", "q2"], 5)


if __name__ == "__main__":
    unittest.main()
