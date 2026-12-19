import random
from collections import Counter

BLOOM_LEVELS = ("Remember", "Understand", "Apply", "Analyze", "Evaluate", "Create")
DEFAULT_BLOOM_WEIGHTS = {
    "Remember": 10, "Understand": 20, "Apply": 30,
    "Analyze": 20, "Evaluate": 10, "Create": 10,
}


def calculate_bloom_distribution(questions, count, topics=None, weights=None):
    """Allocate a weighted target exactly, respecting approved topic-scoped supply."""
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise ValueError("number_of_questions must be a positive integer.")
    weights = weights or DEFAULT_BLOOM_WEIGHTS
    if set(weights) != set(BLOOM_LEVELS) or any(
        isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0
        for value in weights.values()
    ):
        raise ValueError("Bloom distribution weights must give a positive value for every level.")
    topic_keys = {str(topic).casefold() for topic in (topics or [])}
    eligible = [q for q in questions if q.get("classification_status") == "APPROVED"
                and q.get("question_id") and q.get("bloom_level") in BLOOM_LEVELS
                and (not topic_keys or str(q.get("topic") or "").casefold() in topic_keys)]
    eligible = list({q["question_id"]: q for q in eligible}.values())
    available = Counter(q["bloom_level"] for q in eligible)
    if sum(available.values()) < count:
        raise ValueError(
            f"Only {sum(available.values())} distinct approved, classified questions are available "
            f"for the selected topics; {count} requested. Approved availability by Bloom level: "
            + ", ".join(f"{level}={available[level]}" for level in BLOOM_LEVELS) + "."
        )

    allocation = {level: 0 for level in BLOOM_LEVELS}
    remaining = count
    while remaining:
        levels = [level for level in BLOOM_LEVELS if allocation[level] < available[level]]
        weight_total = sum(float(weights[level]) for level in levels)
        quotas = {level: remaining * float(weights[level]) / weight_total for level in levels}
        assigned = 0
        for level in levels:
            amount = min(available[level] - allocation[level], int(quotas[level]))
            allocation[level] += amount
            assigned += amount
        remaining -= assigned
        if remaining:
            order = sorted(levels, key=lambda level: (quotas[level] % 1, float(weights[level])), reverse=True)
            for level in order:
                if remaining == 0:
                    break
                if allocation[level] < available[level]:
                    allocation[level] += 1
                    remaining -= 1
        if not assigned and not any(allocation[level] < available[level] for level in BLOOM_LEVELS):
            break
    return allocation


def select_blueprint_questions(questions, blueprint, rng=None):
    """Validate and select distinct approved questions satisfying a paper blueprint."""
    rng = rng or random
    count = blueprint.get("number_of_questions")
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise ValueError("number_of_questions must be a positive integer.")
    topics = blueprint.get("topics") or []
    if not isinstance(topics, list) or any(not isinstance(t, str) or not t.strip() for t in topics):
        raise ValueError("topics must be a list of non-empty topic names.")
    distribution = blueprint.get("bloom_distribution")
    if distribution is None:
        distribution = calculate_bloom_distribution(
            questions, count, topics, blueprint.get("bloom_weights")
        )
    distribution = distribution or {}
    if not isinstance(distribution, dict) or set(distribution) - set(BLOOM_LEVELS):
        raise ValueError("bloom_distribution contains an unknown Revised Bloom level.")
    normalized = {}
    for level, amount in distribution.items():
        if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
            raise ValueError(f"Bloom count for {level} must be a non-negative integer.")
        normalized[level] = amount
    if sum(normalized.values()) > count:
        raise ValueError("Bloom distribution exceeds number_of_questions.")

    eligible = [q for q in questions if q.get("classification_status") == "APPROVED"]
    requested_topic_keys = {topic.casefold() for topic in topics}
    eligible = [q for q in eligible if not requested_topic_keys or
                str(q.get("topic") or "").casefold() in requested_topic_keys]
    eligible = [q for q in eligible if q.get("question_id")]
    eligible = list({q["question_id"]: q for q in eligible}.values())
    available = Counter(q.get("bloom_level") for q in eligible)
    missing = {level: amount - available[level] for level, amount in normalized.items() if amount > available[level]}
    if missing:
        details = ", ".join(
            f"{level}: need {amount + available[level]}, approved available {available[level]}"
            for level, amount in missing.items()
        )
        status_counts = Counter(str(q.get("classification_status") or "UNKNOWN") for q in questions)
        scoped = [q for q in questions if not requested_topic_keys or
                  str(q.get("topic") or "").casefold() in requested_topic_keys]
        scoped_status = Counter(str(q.get("classification_status") or "UNKNOWN") for q in scoped)
        by_topic_bloom = Counter(
            (str(q.get("topic") or "Unspecified"), str(q.get("bloom_level") or "Unclassified"))
            for q in questions if q.get("classification_status") == "APPROVED"
        )
        by_topic_status = Counter(
            (str(q.get("topic") or "Unspecified"), str(q.get("classification_status") or "UNKNOWN"))
            for q in questions
        )
        topic_details = [f"{topic}/{level}={count}" for (topic, level), count in sorted(by_topic_bloom.items())]
        status_details = [f"{topic}/{status}={count}" for (topic, status), count in sorted(by_topic_status.items())]
        overall_status = ", ".join(f"{key}={status_counts[key]}" for key in
                                    ("APPROVED", "HELD", "PENDING", "CLASSIFYING", "UNKNOWN"))
        scoped_status_text = ", ".join(f"{key}={scoped_status[key]}" for key in
                                        ("APPROVED", "HELD", "PENDING", "CLASSIFYING", "UNKNOWN"))
        topic_text = ", ".join(topics) if topics else "all topics"
        topic_bloom_text = ", ".join(topic_details) if topic_details else "none"
        topic_status_text = ", ".join(status_details) if status_details else "none"
        raise ValueError(
            f"Insufficient approved questions for requested Bloom distribution ({details}). "
            f"Topics requested: {topic_text}. Question status counts: {overall_status}. "
            f"Counts within requested topics: {scoped_status_text}. "
            f"Approved counts by topic/Bloom: {topic_bloom_text}. "
            f"Whole-bank counts by topic/status: {topic_status_text}. "
            "Review HOLD questions or retry classification; unapproved questions are not eligible."
        )

    chosen = []
    chosen_ids = set()
    for level, amount in normalized.items():
        candidates = [q for q in eligible if q.get("bloom_level") == level and q["question_id"] not in chosen_ids]
        rng.shuffle(candidates)
        chosen.extend(candidates[:amount])
        chosen_ids.update(q["question_id"] for q in candidates[:amount])
    remaining = [q for q in eligible if q["question_id"] not in chosen_ids]
    needed = count - len(chosen)
    if len(remaining) < needed:
        raise ValueError(f"Only {len(eligible)} distinct approved questions match the selected topics; {count} requested.")
    chosen.extend(rng.sample(remaining, needed))
    rng.shuffle(chosen)
    if len(chosen) != count or len({q["question_id"] for q in chosen}) != count:
        raise ValueError("Generated paper failed count or duplicate validation.")
    if any(q.get("classification_status") != "APPROVED" for q in chosen):
        raise ValueError("Generated paper contains a question that is not approved.")
    actual_bloom = Counter(q.get("bloom_level") for q in chosen)
    if any(actual_bloom[level] < amount for level, amount in normalized.items()):
        raise ValueError("Generated paper failed Bloom distribution validation.")
    return chosen


def select_questions(questions, count):
    """Select exactly `count` existing eligible questions at random.

    Classification happens before this helper. Callers pass only approved
    questions; this helper does not generate, rewrite, or classify questions.
    The returned positions are 1-based and remain in randomized order.
    """
    if count < 1:
        raise ValueError("Number of questions must be at least 1.")
    if count > len(questions):
        raise ValueError(
            f"Only {len(questions)} approved questions are available."
        )
    return random.sample(range(1, len(questions) + 1), count)
