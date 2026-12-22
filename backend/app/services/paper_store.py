"""Durable generated-paper records backed by the configured database."""

import json

from .question_bank_store import _connect, _default_dsn


class GeneratedPaperStore:
    def __init__(self, dsn=None, content_crypto=None):
        self.dsn = dsn or _default_dsn()
        self.content_crypto = content_crypto

    def create(self, paper_id, bank_id, owner_center_id, exam_name, blueprint, questions):
        ids = [q["question_id"] for q in questions]
        contributing_banks = list(dict.fromkeys(
            [q["bank_id"] for q in questions if q.get("bank_id")] or [bank_id]
        ))
        stored_blueprint = {**blueprint, "source_bank_ids": contributing_banks}
        with _connect(self.dsn) as conn:
            conn.execute(
                """INSERT INTO generated_papers
                   (paper_id, bank_id, owner_center_id, exam_name, blueprint, selected_question_ids)
                   VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb)""",
                (
                    paper_id,
                    bank_id,
                    owner_center_id,
                    exam_name,
                    json.dumps(stored_blueprint),
                    json.dumps(ids),
                ),
            )
            conn.commit()

    def get(self, paper_id, authorizer=None):
        with _connect(self.dsn) as conn:
            paper = conn.execute(
                """SELECT paper_id, bank_id, owner_center_id, exam_name, blueprint,
                          selected_question_ids, status, security_metadata, created_at
                   FROM generated_papers WHERE paper_id = %s""",
                (paper_id,),
            ).fetchone()
            if not paper:
                return None
            paper_header = {"paper_id": paper[0], "bank_id": paper[1], "owner_center_id": paper[2]}
            if authorizer is not None:
                authorizer(paper_header)
            blueprint = paper[4] if isinstance(paper[4], dict) else {}
            source_bank_ids = list(dict.fromkeys(
                [str(b) for b in (blueprint.get("source_bank_ids") or []) if b] + [paper[1]]
            ))
            questions = conn.execute(
                """SELECT q.question_id, q.bank_id, q.source_number, q.question_text, q.formatted,
                          q.topic, q.marks, q.content_ciphertext, q.content_security_metadata
                   FROM question_bank_questions q
                   WHERE q.question_id = ANY(%s) AND q.bank_id = ANY(%s)
                   ORDER BY array_position(%s::text[], q.question_id)""",
                (paper[5], source_bank_ids, paper[5]),
            ).fetchall()
        by_id = {q[0]: q for q in questions}
        selected = [by_id[qid] for qid in paper[5] if qid in by_id]
        decoded = []
        for q in selected:
            qid, qbank_id, source_number, text, formatted, topic, marks, ct, meta = q
            if ct is not None or meta is not None:
                if ct is None or meta is None or self.content_crypto is None:
                    raise RuntimeError("Question content encryption metadata is incomplete.")
                content = self.content_crypto.decrypt_database_content(
                    bytes(ct), f"question:{qbank_id}:{qid}", meta
                )
                text = content.get("text", "")
                formatted = content.get("formatted", {})
                marks = content.get("marks")
            decoded.append({
                "question_id": qid,
                "bank_id": qbank_id,
                "source_number": source_number,
                "text": text,
                "formatted": formatted,
                "topic": topic,
                "marks": float(marks) if marks is not None else None,
            })
        return {
            "paper_id": paper[0],
            "bank_id": paper[1],
            "owner_center_id": paper[2],
            "exam_name": paper[3],
            "blueprint": blueprint,
            "selected_question_ids": paper[5],
            "status": paper[6],
            "security_metadata": paper[7],
            "created_at": paper[8],
            "questions": decoded,
        }

    def update_security(self, paper_id, status, metadata):
        with _connect(self.dsn) as conn:
            conn.execute(
                "UPDATE generated_papers SET status = %s, security_metadata = %s::jsonb WHERE paper_id = %s",
                (status, json.dumps(metadata), paper_id),
            )
            conn.commit()

    def list_for_owner(self, owner_center_id=None, all_centers=False, limit=100):
        with _connect(self.dsn) as conn:
            if all_centers:
                rows = conn.execute(
                    """SELECT paper_id, bank_id, owner_center_id, exam_name, blueprint, status, created_at
                       FROM generated_papers ORDER BY created_at DESC LIMIT %s""",
                    (limit,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """SELECT paper_id, bank_id, owner_center_id, exam_name, blueprint, status, created_at
                       FROM generated_papers WHERE owner_center_id = %s
                       ORDER BY created_at DESC LIMIT %s""",
                    (owner_center_id, limit),
                ).fetchall()
        return [
            {
                "paper_id": row[0],
                "bank_id": row[1],
                "owner_center_id": row[2],
                "exam_name": row[3],
                "blueprint": row[4],
                "status": row[5],
                "created_at": row[6],
            }
            for row in rows
        ]
