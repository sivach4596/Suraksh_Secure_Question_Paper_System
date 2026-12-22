"""Question selection helpers for Suraksh question-paper generation.

All validly extracted, stored questions are eligible immediately — no AI
classification, Bloom taxonomy, or verifier step is required.
"""

import random


def _is_valid_question(question):
    return (
        isinstance(question, dict)
        and bool(question.get("question_id"))
        and isinstance(question.get("text"), str)
        and bool(question["text"].strip())
    )


def get_question_availability(questions, topics=None):
    """Return available valid extracted question count and identified topics."""
    topic_keys = {str(topic).strip().casefold() for topic in (topics or []) if str(topic).strip()}
    distinct = list({q["question_id"]: q for q in questions if _is_valid_question(q)}.values())
    matching = [
        q for q in distinct
        if not topic_keys or str(q.get("topic") or "").strip().casefold() in topic_keys
    ]
    all_topics = sorted({
        str(q["topic"]).strip()
        for q in distinct
        if isinstance(q.get("topic"), str) and q["topic"].strip()
    })
    return {
        "total_extracted": len(distinct),
        "available_count": len(matching),
        "topics": all_topics,
    }


def select_standard_questions(questions, blueprint, rng=None):
    """Select distinct valid extracted questions without duplicates or fabrication."""
    rng = rng or random
    count = blueprint.get("number_of_questions")
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise ValueError("number_of_questions must be a positive integer.")

    topics = blueprint.get("topics") or []
    topic_keys = {str(topic).strip().casefold() for topic in topics if str(topic).strip()}
    allow_partial = bool(blueprint.get("allow_partial"))
    selected_ids = blueprint.get("selected_question_ids") or []

    eligible = [
        q for q in questions
        if _is_valid_question(q)
        and (not topic_keys or str(q.get("topic") or "").strip().casefold() in topic_keys)
    ]
    # Deduplicate by question_id so no question can ever appear twice.
    eligible = list({q["question_id"]: q for q in eligible}.values())

    if selected_ids:
        wanted = list(dict.fromkeys(str(item) for item in selected_ids if str(item).strip()))
        by_id = {q["question_id"]: q for q in eligible}
        chosen = [by_id[qid] for qid in wanted if qid in by_id]
        if len(chosen) != len(wanted):
            raise ValueError("One or more selected questions are unavailable or do not match the selected topics.")
        if len(chosen) > count:
            chosen = chosen[:count]
        elif len(chosen) < count:
            chosen_ids = {item["question_id"] for item in chosen}
            remaining = [q for q in eligible if q["question_id"] not in chosen_ids]
            need = count - len(chosen)
            if len(remaining) < need and not allow_partial:
                raise ValueError(
                    f"Only {len(eligible)} distinct extracted questions match the selected topics; {count} requested."
                )
            chosen.extend(rng.sample(remaining, min(need, len(remaining))))
        return chosen

    if len(eligible) < count:
        if allow_partial and eligible:
            chosen = list(eligible)
            rng.shuffle(chosen)
            return chosen
        raise ValueError(
            f"Only {len(eligible)} distinct extracted questions match the selected topics; {count} requested."
        )

    chosen = rng.sample(eligible, count)
    if len({q["question_id"] for q in chosen}) != count:
        raise ValueError("Generated paper failed distinct question validation.")
    return chosen


def select_questions(questions, count):
    """Select exactly `count` distinct questions at random (1-based positions)."""
    if count < 1:
        raise ValueError("Number of questions must be at least 1.")
    if count > len(questions):
        raise ValueError(f"Only {len(questions)} valid questions are available.")
    return random.sample(range(1, len(questions) + 1), count)
