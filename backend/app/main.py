from pathlib import Path
import asyncio
import logging
from uuid import uuid4
import json
import hashlib
import hmac
import ipaddress
import secrets
from datetime import datetime, timedelta, timezone
from typing import Literal
from fastapi import File, Form, UploadFile
from fastapi import FastAPI, HTTPException, Header, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, model_validator
import psycopg
from .services.face_service import (
    encode_face,
    compare_faces,
    check_liveness,
)
from fastapi import Depends
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from .services.auth import (
    verify_password,
    create_access_token,
    decode_access_token,
    hash_password,
)
from fastapi.responses import RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from .config import settings
from .services.audit import AuditService
from .services.extractor import (
    extract_questions, extract_questions_from_bytes,
    extract_questions_with_diagnostics_from_bytes,
)
from .services.formatter import parse_question
from .services.metadata import MetadataStore
from .services.pdf_generator import generate_pdf_bytes
from .services.security import SecurityManager, create_envelope_crypto_provider
from .services.selector import calculate_bloom_distribution, select_blueprint_questions
from .services.storage import SecureObjectStorage
from .services.schema import ensure_center_schema, ensure_question_bank_schema
from .services.question_bank_store import QuestionBankStore, DuplicateSourceBankError
from .services.bloom_classification import BloomClassificationService
from .services.paper_store import GeneratedPaperStore
from .services.risk import assess_login_risk, required_face_matches
from .services.monitoring import PersistentPaperMonitoringSessions
from .services.topic_classification import TopicClassificationService
from .services.database import connect_database
from .services.rate_limit import SlidingWindowRateLimiter, DatabaseSlidingWindowRateLimiter
from .services.request_metadata import TrustedRequestMetadataMiddleware


ROOT = Path(settings.storage_dir)
ROOT.mkdir(parents=True, exist_ok=True)

(ROOT / "keys").mkdir(parents=True, exist_ok=True)


app = FastAPI(
    title="Suraksh Secure Question Paper System",
    version="4.0.0"
)
app.add_middleware(
    TrustedRequestMetadataMiddleware,
    trusted_proxy_cidrs=settings.trusted_proxy_cidrs,
)


@app.get("/", include_in_schema=False)
def app_root():
    if settings.app_env == "development":
        return RedirectResponse("http://127.0.0.1:5173/", status_code=307)
    return {"service": "Suraksh API", "status": "running"}


security_scheme = HTTPBearer()
pending_face_sessions = {}
auth_rate_limiter = SlidingWindowRateLimiter(limit=10, window_seconds=900)
face_rate_limiter = SlidingWindowRateLimiter(limit=8, window_seconds=600)
monitor_rate_limiter = SlidingWindowRateLimiter(limit=180, window_seconds=600)
shared_rate_limiter = DatabaseSlidingWindowRateLimiter()
active_paper_monitoring = PersistentPaperMonitoringSessions()
topic_classifier = TopicClassificationService()
logger = logging.getLogger("suraksh.startup")
CENTER_REGISTRATION_FACE_TIMEOUT_SECONDS = 60.0


@app.on_event("startup")
async def report_safe_startup_readiness():
    # This confirms only the active process configuration; it never logs key material.
    logger.info("Gemini classification configured=%s classifier_model=%s verifier_model=%s",
                bool(settings.gemini_api_key), settings.gemini_model,
                settings.gemini_verifier_model)


def pending_face_session(user):
    """Return a live, user-bound pre-auth session or consume it as invalid."""
    session_id = user.get("jti")
    session = pending_face_sessions.get(session_id)
    if not session:
        return None
    now = datetime.now(timezone.utc)
    if (session.get("user_id") != str(user.get("sub")) or
            now >= session.get("expires_at", session.get("created_at", now))):
        pending_face_sessions.pop(session_id, None)
        return None
    return session


def enforce_rate_limit(limiter, identity, request):
    client_ip = request_client_ip(request)
    key = hashlib.sha256(f"{identity}|{client_ip}".encode("utf-8")).hexdigest()
    if not limiter.allow(key) or not shared_rate_limiter.allow(key, limiter.limit, limiter.window_seconds):
        raise HTTPException(status_code=429, detail="Too many attempts. Try again later.")


def record_local_security_event(event):
    """Record security events locally without invoking optional external audit adapters."""
    return audit.record_local(event)


def request_client_ip(request: Request) -> str:
    """Use the socket peer unless trusted middleware supplied a validated client IP.

    Never read X-Forwarded-For or similar client-controlled headers here.
    Deployments behind a proxy may set ``scope['suraksh_client_ip']`` only after
    validating that proxy and its forwarding chain.
    """
    value = request.scope.get("suraksh_client_ip")
    if value is None:
        value = request.client.host if request.client else None
    try:
        return str(ipaddress.ip_address(value))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Could not determine client network address.")


def auth_ip_hash(client_ip: str) -> str:
    return hmac.new(settings.jwt_secret.encode("utf-8"),
                    b"suraksh-auth-ip-v1:" + client_ip.encode("ascii"), hashlib.sha256).hexdigest()


def trusted_location_hash(request: Request) -> str | None:
    """HMAC an opaque location key injected by trusted server middleware only."""
    signal = request.scope.get("suraksh_trusted_location")
    if not isinstance(signal, dict) or signal.get("trusted") is not True:
        return None
    if signal.get("source") != "trusted_middleware":
        return None
    location_id = signal.get("location_id")
    if not isinstance(location_id, str) or not location_id.strip() or len(location_id) > 256:
        return None
    message = b"suraksh-trusted-location-v1:" + location_id.strip().encode("utf-8")
    return hmac.new(settings.jwt_secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def persist_login_risk_event(conn, *, actor_hash, user_id, ip_address, outcome, score, level,
                             location_hash=None):
    conn.execute(
        """INSERT INTO login_risk_events
           (actor_hash, user_id, ip_address, outcome, risk_score, risk_level, trusted_location_hash)
           VALUES (%s, %s, %s::inet, %s, %s, %s, %s)""",
        (actor_hash, user_id, ip_address, outcome, max(0, min(int(score), 100)), level, location_hash),
    )


def record_preauth_failure(user, request, reason):
    session = pending_face_session(user)
    if not session:
        return
    client_ip = request_client_ip(request)
    with connect_database() as conn:
        persist_login_risk_event(conn, actor_hash=session["actor_hash"], user_id=int(user["sub"]),
            ip_address=client_ip, outcome="FAILURE", score=session["risk_score"],
            level=session["risk_level"], location_hash=trusted_location_hash(request))
        conn.commit()
    record_local_security_event({"event": "FACE_AUTHENTICATION_FAILED", "actor_hash": session["actor_hash"],
                                 "reason": reason})


security_scheme = HTTPBearer()


def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(security_scheme)
):
    try:
        user = decode_access_token(credentials.credentials)
        actor_hash = user.get("actor_hash")
        signed_ip_hash = user.get("auth_ip_hash")
        if user.get("token_use") != "access" or not actor_hash or not signed_ip_hash:
            raise ValueError("Access token is incomplete or not fully authenticated.")
        client_ip = request_client_ip(request)
        if not hmac.compare_digest(signed_ip_hash, auth_ip_hash(client_ip)):
            with connect_database() as conn:
                persist_login_risk_event(conn, actor_hash=actor_hash, user_id=int(user["sub"]),
                    ip_address=client_ip, outcome="RISK_DENIED", score=25, level="MEDIUM",
                    location_hash=trusted_location_hash(request))
                conn.commit()
            record_local_security_event({"event": "DIRECT_API_IP_CHANGE_DENIED", "actor_hash": actor_hash})
            raise ValueError("Access token request context changed.")
        location_hash = trusted_location_hash(request)
        token_location_hash = user.get("trusted_location_hash")
        if location_hash and token_location_hash and not hmac.compare_digest(location_hash, token_location_hash):
            with connect_database() as conn:
                persist_login_risk_event(conn, actor_hash=actor_hash, user_id=int(user["sub"]),
                    ip_address=client_ip, outcome="RISK_DENIED", score=25, level="MEDIUM",
                    location_hash=location_hash)
                conn.commit()
            record_local_security_event({"event": "DIRECT_API_LOCATION_CHANGE_DENIED", "actor_hash": actor_hash})
            raise ValueError("Access token request context changed.")
        with connect_database() as conn:
            lock = conn.execute("SELECT locked_until FROM login_risk_locks WHERE actor_hash=%s", (actor_hash,)).fetchone()
        if lock and lock[0] > datetime.now(timezone.utc):
            record_local_security_event({"event": "PROTECTED_API_LOCKOUT_DENIED", "actor_hash": actor_hash})
            raise ValueError("Account is temporarily locked.")
        return user
    except Exception:
        raise HTTPException(
            status_code=401,
            detail="Invalid or expired token"
        )


def get_face_auth_context(credentials: HTTPAuthorizationCredentials = Depends(security_scheme)):
    try:
        user = decode_access_token(credentials.credentials)
        token_use = user.get("token_use")
        if token_use == "access":
            return user
        if token_use != "preauth" or not pending_face_session(user):
            raise ValueError("Pre-authentication session is invalid.")
        return user
    except Exception:
        raise HTTPException(status_code=401, detail="Invalid or expired authentication session.")


def require_role(required_role: str):
    def role_checker(current_user=Depends(get_current_user)):
        if current_user["role"] != required_role:
            raise HTTPException(
                status_code=403,
                detail="Access denied"
            )
        return current_user

    return role_checker


def require_master_admin(current_user=Depends(get_current_user)):
    if current_user.get("role") not in {"CONTROLLER", "MASTER_CENTER"}:
        raise HTTPException(status_code=403, detail="Master Center access required.")
    if current_user.get("role") == "MASTER_CENTER" and not current_user.get("center_id"):
        raise HTTPException(status_code=403, detail="Master account is not linked to a center.")
    return current_user


def require_question_reviewer(current_user=Depends(get_current_user)):
    """Allow controllers, owning masters, and officers reviewing their own center."""
    if current_user.get("role") not in {"CONTROLLER", "MASTER_CENTER", "CENTER_OFFICER"}:
        raise HTTPException(status_code=403, detail="Question review access required.")
    if current_user.get("role") in {"MASTER_CENTER", "CENTER_OFFICER"} and not current_user.get("center_id"):
        raise HTTPException(status_code=403, detail="Account is not linked to a center.")
    return current_user


def managed_center_ids(conn, current_user):
    if current_user.get("role") == "CONTROLLER":
        rows = conn.execute("SELECT id FROM exam_centers").fetchall()
    else:
        center_id = current_user.get("center_id")
        if not center_id:
            raise HTTPException(status_code=403, detail="Master account is not linked to a center.")
        rows = conn.execute(
            """
            WITH RECURSIVE center_tree(id) AS (
                SELECT id FROM exam_centers WHERE id = %s
                UNION
                SELECT child.id
                FROM exam_centers child
                JOIN center_tree parent ON child.parent_center_id = parent.id
            )
            SELECT id FROM center_tree
            """,
            (center_id,),
        ).fetchall()
    return {row[0] for row in rows}


def ensure_master_resource_access(resource, current_user):
    if current_user.get("role") != "MASTER_CENTER":
        return
    owner_center_id = resource.get("owner_center_id")
    if owner_center_id is None and isinstance(resource.get("metadata"), dict):
        owner_center_id = resource["metadata"].get("owner_center_id")
    if str(owner_center_id) != str(current_user.get("center_id")):
        raise HTTPException(status_code=403, detail="This resource belongs to another center.")


def ensure_question_bank_source_access(resource, current_user):
    """Require a verified session and an explicit matching center for faculty."""
    role = current_user.get("role")
    if role == "CONTROLLER":
        return
    if role == "MASTER_CENTER":
        ensure_master_resource_access(resource, current_user)
        return
    if role == "CENTER_OFFICER":
        owner_center_id = resource.get("owner_center_id")
        if owner_center_id is None or str(owner_center_id) != str(current_user.get("center_id")):
            raise HTTPException(status_code=403, detail="This source is not assigned to your center.")
        return
    raise HTTPException(status_code=403, detail="Question-bank source access denied.")


allowed_origins = [
    origin.strip()
    for origin in settings.cors_origins.split(",")
    if origin.strip()
]
local_frontend_origins = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:5174",
    "http://127.0.0.1:5174",
]
if set(allowed_origins).intersection(local_frontend_origins):
    allowed_origins = list(dict.fromkeys(allowed_origins + local_frontend_origins))

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


question_banks = {}

key_provider = create_envelope_crypto_provider(
    settings.app_env,
    settings.development_key_secret.encode() if settings.development_key_secret else None,
    str(ROOT / "keys"),
)
security = SecurityManager(str(ROOT / "keys"), key_provider)
object_storage = SecureObjectStorage()
metadata_store = MetadataStore()
audit = AuditService()
question_bank_store = QuestionBankStore(content_crypto=security)
paper_store = GeneratedPaperStore(content_crypto=security)
bloom_classifier = BloomClassificationService()
if hasattr(topic_classifier.provider, "readiness_provider"):
    topic_classifier.provider.readiness_provider = bloom_classifier.provider


def load_question_bank(bank_id: str, current_user=None, *, source_access=False):
    """Authorize against the bank owner before fetching/decrypting question content."""
    authorizer = None
    if current_user is not None:
        if source_access:
            authorizer = lambda resource: ensure_question_bank_source_access(resource, current_user)
        else:
            authorizer = lambda resource: ensure_master_resource_access(resource, current_user)
    bank = question_bank_store.get_bank(bank_id, authorizer=authorizer)
    if bank:
        question_banks[bank_id] = bank
    return bank


def load_question_bank_metadata(bank_id: str, current_user):
    """Authorize and load metadata only, without decrypting extracted questions."""
    return question_bank_store.get_bank_metadata(
        bank_id,
        authorizer=lambda resource: ensure_question_bank_source_access(resource, current_user),
    )


def list_question_banks(current_user):
    if current_user.get("role") not in {"CONTROLLER", "MASTER_CENTER", "CENTER_OFFICER"}:
        raise HTTPException(status_code=403, detail="Question-bank access denied.")
    return question_bank_store.list_banks(
        authorizer=lambda resource: ensure_question_bank_source_access(resource, current_user)
    )


def load_generated_paper(paper_id: str, current_user=None):
    authorizer = None
    if current_user is not None:
        authorizer = lambda resource: ensure_master_resource_access(resource, current_user)
    paper = paper_store.get(paper_id, authorizer=authorizer)
    if not paper:
        return None
    question_records = paper["questions"]
    paper["source_numbers"] = [q["source_number"] for q in question_records]
    paper["questions"] = [q["text"] for q in question_records]
    paper["question_ids"] = list(paper["selected_question_ids"])
    paper["secured"] = paper["status"] == "SECURED"
    paper["metadata"] = paper["security_metadata"]
    return paper


class GenerateRequest(BaseModel):
    bank_id: str
    number_of_questions: int = Field(ge=1, le=500)
    exam_name: str = Field(default="Question Paper", min_length=1, max_length=160)
    topics: list[str] = Field(default_factory=list, max_length=100)
    bloom_distribution: dict[str, int] = Field(default_factory=dict)
    total_marks: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def validate_blueprint(self):
        if len(set(topic.strip().casefold() for topic in self.topics)) != len(self.topics):
            raise ValueError("topics must not contain duplicates.")
        return self


class DistributionPreviewRequest(BaseModel):
    bank_id: str
    number_of_questions: int = Field(ge=1, le=500)
    topics: list[str] = Field(default_factory=list, max_length=100)


class ManualQuestionReviewRequest(BaseModel):
    bloom_level: Literal["Remember", "Understand", "Apply", "Analyze", "Evaluate", "Create"]
    evidence: list[str] = Field(min_length=1, max_length=3)
    note: str = Field(min_length=20, max_length=2000)
    topic: str | None = Field(default=None, min_length=2, max_length=80)


class SecureRequest(BaseModel):
    release_at: datetime | None = None


class PaperAssignmentRequest(BaseModel):
    paper_id: str
    center_id: int | None = None
    center_ids: list[int] | None = None
    release_at: datetime


class MonitoringFailureRequest(BaseModel):
    reason: Literal["camera_permission_denied", "camera_disconnected", "capture_failed", "stale_heartbeat"]
    monitoring_session: str | None = None


@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "environment": settings.app_env,
        "storage": object_storage.mode,
        "metadata": metadata_store.mode,
        "audit": (
            "hyperledger-fabric"
            if settings.fabric_audit_url
            else "local-audit-fallback"
        ),
        "gemini_classification": {
            "configured": bool(settings.gemini_api_key),
            "classifier_model": settings.gemini_model,
            "verifier_model": settings.gemini_verifier_model,
            "fallback_model": settings.gemini_fallback_model,
        },
    }


@app.get("/api/controller/gemini-readiness")
async def gemini_readiness(check_connectivity: bool = Query(default=False),
                           include_free_tier_candidates: bool = Query(default=False),
                           current_user=Depends(require_role("CONTROLLER"))):
    """Inspect active Gemini config; network check runs only on explicit request."""
    result = {"configured": bool(settings.gemini_api_key),
              "classifier_model": settings.gemini_model,
              "verifier_model": settings.gemini_verifier_model,
              "fallback_model": settings.gemini_fallback_model,
              "circuit_breaker": bloom_classifier.provider.circuit_breaker.snapshot(),
              "connectivity_checked": False}
    if check_connectivity:
        check = await bloom_classifier.provider.check_connectivity(
            include_free_tier_candidates=include_free_tier_candidates
        )
        result.update(check)
        result["connectivity_checked"] = check.get("connectivity_checked", not check.get("retry_suppressed", False))
        audit.record_local({"event": "GEMINI_CONNECTIVITY_CHECK",
                            "actor": current_user.get("username"),
                            "configured": result["configured"],
                            "reachable": result.get("reachable", False)})
    return result


@app.post("/api/controller/gemini-connectivity/retry")
async def retry_gemini_connectivity(current_user=Depends(require_role("CONTROLLER"))):
    """Controller-triggered minimal connectivity probe; sends no bank content."""
    check = await bloom_classifier.provider.check_connectivity()
    audit.record_local({
        "event": "GEMINI_CONNECTIVITY_RETRY",
        "actor": current_user.get("username"),
        "configured": check.get("configured", False),
        "reachable": check.get("reachable", False),
        "retry_suppressed": check.get("retry_suppressed", False),
        "circuit_breaker": check.get("circuit_breaker", {}).get("state"),
    })
    return {**check, "connectivity_checked": check.get("connectivity_checked", True)}

@app.get("/api/auth/me")
def get_me(current_user=Depends(get_current_user)):
    return {
        "user": current_user
    }
@app.post("/api/question-bank/upload")
async def upload_question_bank(
    file: UploadFile = File(...),
    confirm_cross_center_duplicate: bool = Form(default=False),
    current_user=Depends(require_master_admin)
):
    if not file.filename:
        raise HTTPException(400, "No file selected.")

    ext = Path(file.filename).suffix.lower()

    if ext not in [".pptx", ".pdf"]:
        raise HTTPException(
            400,
            "Only PPTX and PDF files are supported."
        )

    bank_id = uuid4().hex
    file_bytes = await file.read()
    source_sha256 = hashlib.sha256(file_bytes).hexdigest()
    try:
        ensure_center_schema()
        ensure_question_bank_schema()
        source_matches = question_bank_store.inspect_source_hash(
            source_sha256, current_user.get("center_id")
        )
    except Exception as exc:
        raise HTTPException(503, "Could not verify whether this question bank is already stored.") from exc
    duplicate_banks = source_matches["same_center_banks"]
    if duplicate_banks:
        raise HTTPException(
            409,
            detail={"code": "DUPLICATE_SAME_CENTER", "scope": "same_center",
                    "message": "This exact source file is already stored in your center. Open the existing bank instead of uploading a duplicate.",
                    "existing_banks": duplicate_banks},
        )
    if source_matches["cross_center_duplicate"] and not confirm_cross_center_duplicate:
        raise HTTPException(
            409,
            detail={"code": "CROSS_CENTER_DUPLICATE_CONFIRMATION_REQUIRED",
                    "scope": "cross_center", "duplicate_source_warning": True,
                    "message": "This exact source file is stored by another center. Confirm that this center should keep its own isolated copy before continuing."},
        )
    try:
        raw, questions = extract_questions_from_bytes(file_bytes, file.filename)

    except Exception as e:
        raise HTTPException(
            400,
            f"Could not process file: {e}"
        )

    if not questions:
        raise HTTPException(
            400,
            "No numbered questions were detected. "
            "Use formats such as 1., 2., 3. ..."
        )

    candidate_topics = sorted({q.get("topic") for q in questions if q.get("topic")})
    for question in questions:
        if question.get("topic"):
            question["topic_status"] = "HEADING"
            question["topic_confidence"] = 1.0
        else:
            topic_result = await topic_classifier.classify_question(question, candidate_topics)
            question.update(topic_result)

    try:
        encrypted_source, source_security_metadata = security.encrypt_source_file(
            file_bytes, bank_id, source_sha256
        )
        object_name = f"question-banks/{bank_id}{ext}.enc"
        source_reference = object_storage.put(
            object_name,
            encrypted_source,
            content_type="application/vnd.suraksh.encrypted-source",
        )
    except Exception as exc:
        raise HTTPException(503, "Could not securely store the uploaded question bank.") from exc

    bank = {
        "bank_id": bank_id,
        "filename": file.filename,
        "path": source_reference,
        "raw_text": raw,
        "questions": questions,
        "owner_center_id": current_user.get("center_id"),
        "source_sha256": source_sha256,
        "status": "PROCESSING",
    }
    try:
        question_bank_store.create_bank(
            bank_id=bank_id,
            owner_center_id=current_user.get("center_id"),
            filename=file.filename,
            source_path=source_reference,
            source_sha256=bank["source_sha256"],
            questions=questions,
            source_security_metadata=source_security_metadata,
            allow_cross_center_duplicate=confirm_cross_center_duplicate,
        )
    except DuplicateSourceBankError as exc:
        # This uniquely named encrypted object was written by this request,
        # but the advisory-locked DB transaction rejected its bank insert.
        # Remove only that unreferenced race-loser object; ordinary database
        # failures retain their encrypted object for recoverable reconciliation.
        try:
            object_storage.delete(object_name)
        except Exception:
            pass
        detail = {"scope": exc.scope}
        if exc.scope == "same_center":
            detail.update({"code": "DUPLICATE_SAME_CENTER",
                           "message": "This exact source file was uploaded to your center concurrently. Open the existing bank instead.",
                           "existing_banks": [{"bank_id": bank_id} for bank_id in exc.existing_bank_ids]})
        else:
            detail.update({"code": "CROSS_CENTER_DUPLICATE_CONFIRMATION_REQUIRED",
                           "duplicate_source_warning": True,
                           "message": "This exact source file was stored by another center while the upload was processing. Explicit confirmation is required to keep a separate center-owned copy."})
        raise HTTPException(409, detail=detail) from exc
    except Exception as exc:
        # Keep the encrypted object as a recoverable orphan. Never remove the
        # only successfully persisted source copy after a database failure.
        raise HTTPException(500, "Could not persist the uploaded question bank.") from exc

    question_banks[bank_id] = bank

    for question in questions:
        question_bank_store.mark_classifying(bank_id, question["question_id"])
        result = await bloom_classifier.classify_question(question)
        question_bank_store.save_classification(bank_id, question["question_id"], result)
        question.update({
            "classification_status": result["status"],
            "bloom_level": (result.get("classification") or {}).get("bloom_level"),
            "confidence": (result.get("classification") or {}).get("confidence"),
            "confidence_scores": (result.get("classification") or {}).get("scores", {}),
            "explanation": (result.get("classification") or {}).get("explanation"),
            "evidence": (result.get("classification") or {}).get("evidence", []),
            "verification_status": (result.get("verification") or {}).get("status"),
            "verification_bloom_level": (result.get("verification") or {}).get("bloom_level"),
            "verification_confidence": (result.get("verification") or {}).get("confidence"),
            "validation_result": result.get("validation", {}),
            "hold_reason": result.get("hold_reason"),
            "classifier_model": result.get("classifier_model"),
            "verifier_model": result.get("verifier_model"),
            "unit": None,
            "marks": None,
        })
        for event in result.get("events", []):
            audit.record({
                **event,
                "actor": current_user.get("username"),
                "center_id": current_user.get("center_id"),
                "bank_id": bank_id,
                "question_id": question["question_id"],
            })

    completion = question_bank_store.finish_bank(bank_id)
    bank.update(completion)
    bank["question_count"] = len(questions)

    return {
        "bank_id": bank_id,
        "filename": file.filename,
        "question_count": len(questions),
        "status": completion["status"],
        "approved_count": completion["approved_count"],
        "held_count": completion["held_count"],
        "questions": questions,
    }


@app.post("/api/question-bank/preview")
async def preview_question_bank(file: UploadFile = File(...),
                               confirm_cross_center_duplicate: bool = Form(default=False),
                               current_user=Depends(require_master_admin)):
    """Check source identity before extraction, then preview only after confirmation."""
    if not file.filename or Path(file.filename).suffix.lower() not in {".pdf", ".pptx"}:
        raise HTTPException(400, "Only PDF and PPTX files are supported.")
    data = await file.read()
    source_sha256 = hashlib.sha256(data).hexdigest()
    try:
        ensure_center_schema()
        ensure_question_bank_schema()
        source_matches = question_bank_store.inspect_source_hash(
            source_sha256, current_user.get("center_id")
        )
    except Exception as exc:
        raise HTTPException(503, "Could not check for an existing question-bank source.") from exc
    if source_matches["same_center_banks"]:
        raise HTTPException(409, detail={
            "code": "DUPLICATE_SAME_CENTER", "scope": "same_center",
            "message": "This exact source file is already stored in your center. Open the existing bank instead of uploading a duplicate.",
            "existing_banks": source_matches["same_center_banks"],
        })
    if source_matches["cross_center_duplicate"] and not confirm_cross_center_duplicate:
        return {
            "filename": Path(file.filename).name,
            "source_sha256": source_sha256,
            "duplicate_source_warning": True,
            "requires_confirmation": True,
            "message": "This exact source file is stored by another center. Confirm that this center should keep its own isolated copy before extracting or classifying it.",
        }
    try:
        _, questions, report = extract_questions_with_diagnostics_from_bytes(data, file.filename)
    except Exception as exc:
        # Keep parser internals and source content out of client-visible errors.
        raise HTTPException(400, "Could not extract readable text from this document.") from exc
    report["classification_started"] = False
    report["question_count"] = len(questions)
    report["cross_center_duplicate"] = source_matches["cross_center_duplicate"]
    return {"filename": Path(file.filename).name, "report": report,
            "source_sha256": source_sha256,
            "questions": [{"source_number": q["source_number"],
                           "source_reference": q["source_reference"],
                           "text": q["text"]} for q in questions]}


@app.get("/api/question-bank/{bank_id}/source")
def get_question_bank_source(bank_id: str, current_user=Depends(get_current_user)):
    """Return an authorized source file decrypted in memory, never from a temp file."""
    ensure_question_bank_schema()
    bank = load_question_bank_metadata(bank_id, current_user)
    if not bank:
        raise HTTPException(404, "Question bank not found.")
    ensure_question_bank_source_access(bank, current_user)
    metadata = bank.get("source_security_metadata")
    if not isinstance(metadata, dict):
        raise HTTPException(410, "This historical source is not available through secure retrieval.")
    if not hmac.compare_digest(str(metadata.get("source_sha256", "")), str(bank.get("source_sha256", ""))):
        raise HTTPException(503, "Question-bank source verification failed.")
    try:
        encrypted_bytes = object_storage.get_reference(bank["path"])
        plaintext = security.decrypt_source_file(encrypted_bytes, bank_id, metadata)
    except Exception as exc:
        audit.record({"event": "QUESTION_BANK_SOURCE_DECRYPTION_FAILED", "bank_id": bank_id,
                      "actor": current_user.get("username"), "center_id": current_user.get("center_id")})
        raise HTTPException(503, "Question-bank source verification failed.") from exc
    content_type = ("application/pdf" if Path(bank["filename"]).suffix.lower() == ".pdf"
                    else "application/vnd.openxmlformats-officedocument.presentationml.presentation")
    safe_filename = "".join(ch for ch in Path(bank["filename"]).name if ch.isalnum() or ch in "._ -")
    audit.record({"event": "QUESTION_BANK_SOURCE_RETRIEVED", "bank_id": bank_id,
                  "actor": current_user.get("username"), "center_id": current_user.get("center_id")})
    return Response(
        content=plaintext,
        media_type=content_type,
        headers={"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache",
                 "X-Content-Type-Options": "nosniff",
                 "Content-Disposition": f'attachment; filename="{safe_filename}"'},
    )


@app.get("/api/question-bank/{bank_id}/questions")
def get_questions(
    bank_id: str,
    current_user=Depends(get_current_user)
):
    ensure_question_bank_schema()
    bank = load_question_bank(bank_id, current_user, source_access=True)

    if not bank:
        raise HTTPException(
            404,
            "Question bank not found."
        )

    ensure_question_bank_source_access(bank, current_user)

    return Response(
        content=json.dumps({
        "count": len(bank["questions"]),
        "approved_count": bank["approved_count"],
        "held_count": bank["held_count"],
        "status": bank["status"],
        "questions": bank["questions"],
        }, default=str),
        media_type="application/json",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache",
                 "X-Content-Type-Options": "nosniff"},
    )


@app.get("/api/question-bank")
def list_question_banks_api(current_user=Depends(get_current_user)):
    """List metadata for banks visible to this controller or exact-center user."""
    ensure_question_bank_schema()
    return Response(
        content=json.dumps({"banks": list_question_banks(current_user)}, default=str),
        media_type="application/json",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache",
                 "X-Content-Type-Options": "nosniff"},
    )


@app.post("/api/question-bank/{bank_id}/questions/{question_id}/review-approve")
def manually_approve_question(
    bank_id: str,
    question_id: str,
    review: ManualQuestionReviewRequest,
    current_user=Depends(require_question_reviewer),
):
    """Approve an uncertain question only after explicit evidence-backed review."""
    ensure_question_bank_schema()
    bank = load_question_bank(bank_id, current_user, source_access=True)
    if not bank:
        raise HTTPException(status_code=404, detail="Question bank not found.")
    ensure_question_bank_source_access(bank, current_user)
    if not any(question["question_id"] == question_id for question in bank["questions"]):
        raise HTTPException(status_code=404, detail="Question not found in this question bank.")
    try:
        result = question_bank_store.approve_manual_review(
            bank_id, question_id, bloom_level=review.bloom_level,
            evidence=review.evidence, note=review.note, topic=review.topic,
            reviewer=current_user.get("username"),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    audit.record_local({
        "event": "QUESTION_MANUALLY_REVIEWED_AND_APPROVED",
        "actor": current_user.get("username"), "center_id": current_user.get("center_id"),
        "bank_id": bank_id, "question_id": question_id,
        "bloom_level": review.bloom_level, "topic_assigned": bool(review.topic),
    })
    refreshed = load_question_bank(bank_id, current_user)
    question = next(item for item in refreshed["questions"] if item["question_id"] == question_id)
    return Response(
        content=json.dumps({"question": question, "bank": {key: refreshed[key] for key in
            ("status", "question_count", "approved_count", "held_count")}}, default=str),
        media_type="application/json",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache",
                 "X-Content-Type-Options": "nosniff"},
    )


@app.post("/api/question-bank/{bank_id}/questions/{question_id}/reclassify")
async def reclassify_question(
    bank_id: str,
    question_id: str,
    request: Request,
    current_user=Depends(require_question_reviewer),
):
    """Explicitly retry bounded Bloom classification for a held/pending row."""
    enforce_rate_limit(auth_rate_limiter, f"question-reclassify:{current_user.get('sub')}", request)
    ensure_question_bank_schema()
    bank = load_question_bank(bank_id, current_user, source_access=True)
    if not bank:
        raise HTTPException(status_code=404, detail="Question bank not found.")
    ensure_question_bank_source_access(bank, current_user)
    question = next((item for item in bank["questions"] if item["question_id"] == question_id), None)
    if question is None:
        raise HTTPException(status_code=404, detail="Question not found in this question bank.")
    if question.get("classification_status") not in {"HELD", "PENDING"}:
        raise HTTPException(status_code=409, detail="Only HOLD or pending questions can be reclassified.")
    result = await bloom_classifier.classify_question(question)
    if result.get("status") == "APPROVED":
        # Retrying an uncertain question may improve its evidence, but only a
        # separate, explicit reviewer action can move a held row into selection.
        result["status"] = "HELD"
        result["hold_reason"] = "Reclassification completed. Explicit faculty review is still required before paper generation."
        validation = result.setdefault("validation", {})
        validation.update({"decision": "RECLASSIFIED_REQUIRES_REVIEW", "verified": False})
        result["events"] = [event for event in result.get("events", [])
                             if event.get("event") != "QUESTION_AUTO_APPROVED"]
        result["events"].append({"event": "QUESTION_RECLASSIFIED_REQUIRES_REVIEW",
                                 "bloom_level": (result.get("classification") or {}).get("bloom_level")})
    question_bank_store.save_classification(bank_id, question_id, result)
    audit.record_local({
        "event": "QUESTION_RECLASSIFICATION_RETRIED",
        "actor": current_user.get("username"), "center_id": current_user.get("center_id"),
        "bank_id": bank_id, "question_id": question_id,
        "status": result.get("status"),
        "bloom_level": (result.get("classification") or {}).get("bloom_level"),
    })
    refreshed = load_question_bank(bank_id, current_user)
    updated_question = next(item for item in refreshed["questions"] if item["question_id"] == question_id)
    return Response(
        content=json.dumps({"question": updated_question, "status": result.get("status"),
                            "hold_reason": result.get("hold_reason")}, default=str),
        media_type="application/json",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache",
                 "X-Content-Type-Options": "nosniff"},
    )
class LoginRequest(BaseModel):
    username: str
    password: str


@app.post("/api/auth/login")
def login(data: LoginRequest, request: Request):
    normalized_username = data.username.strip().casefold()
    actor_hash = hashlib.sha256(normalized_username.encode("utf-8")).hexdigest()
    ensure_center_schema()
    enforce_rate_limit(auth_rate_limiter, actor_hash, request)
    session_now = datetime.now(timezone.utc)
    for pending_id, pending in list(pending_face_sessions.items()):
        if (session_now - pending["created_at"]).total_seconds() > 300:
            pending_face_sessions.pop(pending_id, None)
    client_ip = request_client_ip(request)
    location_hash = trusted_location_hash(request)
    with connect_database() as conn:
        row = conn.execute(
            """
            SELECT u.id, u.username, u.password_hash, u.role, u.center_id,
                   u.is_active, ec.name
            FROM users u
            LEFT JOIN exam_centers ec ON ec.id = u.center_id
            WHERE LOWER(u.username) = LOWER(%s)
            """,
            (data.username,),
        ).fetchone()
        risk_context = conn.execute(
            """SELECT
                 (SELECT COUNT(*) FROM login_risk_events
                    WHERE actor_hash = %s AND outcome = 'FAILURE' AND risk_level <> 'LOCKED_ATTEMPT'
                      AND created_at >= NOW() - INTERVAL '15 minutes'),
                 (SELECT COUNT(*) FROM login_risk_events
                    WHERE ip_address = %s::inet AND risk_level <> 'LOCKED_ATTEMPT'
                      AND created_at >= NOW() - INTERVAL '15 minutes'),
                 COALESCE((SELECT ip_address <> %s::inet FROM login_risk_events
                    WHERE actor_hash = %s AND outcome = 'SUCCESS'
                    ORDER BY event_id DESC LIMIT 1), FALSE),
                 (SELECT locked_until FROM login_risk_locks WHERE actor_hash = %s),
                 (SELECT trusted_location_hash FROM login_risk_events
                    WHERE actor_hash = %s AND outcome = 'SUCCESS' AND trusted_location_hash IS NOT NULL
                    ORDER BY event_id DESC LIMIT 1)""",
            (actor_hash, client_ip, client_ip, actor_hash, actor_hash, actor_hash),
        ).fetchone()

    failed_attempts, ip_attempts = int(risk_context[0]), int(risk_context[1])
    trusted_changed = bool(location_hash and risk_context[4] and location_hash != risk_context[4].strip())
    risk = assess_login_risk(failed_attempts, bool(risk_context[2]), ip_attempts, trusted_changed)
    if risk_context[3] and risk_context[3] > datetime.now(timezone.utc):
        with connect_database() as conn:
            persist_login_risk_event(conn, actor_hash=actor_hash, user_id=row[0] if row else None,
                ip_address=client_ip, outcome="RISK_DENIED", score=risk["score"], level="LOCKED",
                location_hash=location_hash)
            conn.commit()
        record_local_security_event({"event": "LOGIN_LOCKOUT_ENFORCED", "actor_hash": actor_hash})
        raise HTTPException(status_code=429, detail="Sign-in temporarily blocked. Try again later.")

    if not row:
        with connect_database() as conn:
            persist_login_risk_event(conn, actor_hash=actor_hash, user_id=None, ip_address=client_ip,
                outcome="FAILURE", score=risk["score"], level=risk["level"], location_hash=location_hash)
            conn.commit()
        record_local_security_event({"event": "LOGIN_REJECTED", "actor_hash": actor_hash,
                                     "reason": "INVALID_CREDENTIALS"})
        raise HTTPException(status_code=401, detail="Invalid username or password")

    user_id, username, password_hash, role, center_id, is_active, center_name = row

    if not is_active or not verify_password(data.password, password_hash):
        with connect_database() as conn:
            persist_login_risk_event(conn, actor_hash=actor_hash, user_id=user_id, ip_address=client_ip,
                outcome="FAILURE", score=risk["score"], level=risk["level"], location_hash=location_hash)
            conn.commit()
        record_local_security_event({"event": "LOGIN_REJECTED", "actor_hash": actor_hash,
                                     "reason": "INVALID_CREDENTIALS"})
        raise HTTPException(status_code=401, detail="Invalid username or password")

    if risk["level"] in {"high", "critical"}:
        lock_minutes = risk["lockout_minutes"]
        with connect_database() as conn:
            persist_login_risk_event(conn, actor_hash=actor_hash, user_id=user_id, ip_address=client_ip,
                outcome="RISK_DENIED", score=risk["score"], level=risk["level"], location_hash=location_hash)
            conn.execute(
                """INSERT INTO login_risk_locks (actor_hash, locked_until, risk_level, updated_at)
                   VALUES (%s, NOW() + make_interval(mins => %s), %s, NOW())
                   ON CONFLICT (actor_hash) DO UPDATE SET locked_until=EXCLUDED.locked_until,
                       risk_level=EXCLUDED.risk_level, updated_at=NOW()""",
                (actor_hash, lock_minutes, risk["level"].upper()),
            )
            conn.commit()
        record_local_security_event({"event": "LOGIN_RISK_LOCKED", "actor_hash": actor_hash,
                                     "risk_score": risk["score"], "risk_level": risk["level"],
                                     "lockout_minutes": lock_minutes, "reasons": risk["reasons"]})
        raise HTTPException(status_code=429, detail="Sign-in temporarily blocked. Try again later.")

    record_local_security_event({"event": "LOGIN_PASSWORD_ACCEPTED", "actor_hash": actor_hash,
                                 "risk_score": risk["score"], "risk_level": risk["level"],
                                 "reasons": risk["reasons"]})

    session_id = uuid4().hex
    created_at = datetime.now(timezone.utc)
    pending_face_sessions[session_id] = {"user_id": str(user_id), "live": False, "created_at": created_at,
                                         "expires_at": created_at + timedelta(minutes=5),
                                         "required_matches": required_face_matches(risk["level"]), "matches": 0,
                                         "actor_hash": actor_hash, "client_ip": client_ip,
                                         "trusted_location_hash": location_hash,
                                         "risk_score": risk["score"], "risk_level": risk["level"]}
    token = create_access_token(
        user_id=user_id,
        username=username,
        role=role,
        center_id=center_id,
        token_use="preauth",
        expires_minutes=5,
        jti=session_id,
    )

    return {
        "pre_auth_token": token,
        "token_type": "bearer",
        "user": {
            "id": user_id,
            "username": username,
            "role": role,
            "center_id": center_id,
            "center_name": center_name,
            "risk_level": risk["level"],
            "required_face_matches": required_face_matches(risk["level"]),
        },
    }


@app.get("/api/auth/centers")
def get_registration_parent_centers():
    """Return active Master Centers for unauthenticated Sub-Center registration."""
    ensure_center_schema()
    with connect_database() as conn:
        rows = conn.execute(
            """
            SELECT ec.id, ec.name, ec.code
            FROM exam_centers ec
            WHERE ec.is_active = TRUE
              AND EXISTS (
                  SELECT 1 FROM users u
                  WHERE u.center_id = ec.id AND u.role = 'MASTER_CENTER' AND u.is_active = TRUE
              )
            ORDER BY ec.name
            """
        ).fetchall()
    return {
        "centers": [
            {"id": row[0], "name": row[1], "code": row[2]}
            for row in rows
        ]
    }


def _validate_center_registration_fields(name, code, username, password):
    name = name.strip()
    code = code.strip().upper()
    username = username.strip().lower()
    if not 2 <= len(name) <= 120:
        raise HTTPException(status_code=400, detail="Center name must be 2 to 120 characters.")
    if not 2 <= len(code) <= 32:
        raise HTTPException(status_code=400, detail="Center code must be 2 to 32 characters.")
    if not 3 <= len(username) <= 64:
        raise HTTPException(status_code=400, detail="Username must be 3 to 64 characters.")
    if len(password) < 8 or len(password.encode("utf-8")) > 72:
        raise HTTPException(status_code=400, detail="Password must be 8 to 72 bytes.")
    return name, code, username


async def _registration_face_embedding(files: list[UploadFile]):
    if len(files) < 3:
        raise HTTPException(status_code=400, detail="Capture your face with at least 3 camera frames.")
    if len(files) > 5:
        raise HTTPException(status_code=400, detail="No more than five camera frames are accepted.")
    frames = []
    for file in files:
        image_bytes = await file.read()
        if not image_bytes:
            raise HTTPException(status_code=400, detail="An empty camera frame was received.")
        if len(image_bytes) > 5 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="Camera frame exceeds the allowed size.")
        frames.append(image_bytes)
    try:
        liveness = await run_in_threadpool(check_liveness, frames)
        if not liveness["live"]:
            raise HTTPException(
                status_code=400,
                detail=f"Face registration liveness check failed: {liveness['reason']}. Please move your head slightly and capture again.",
            )
        encoding = await run_in_threadpool(encode_face, frames[-1])
        return json.dumps(encoding)
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Face verification could not be completed. Check the camera frames and try again.") from exc


@app.post("/api/auth/center-registration-requests")
async def request_center_registration(
    name: str = Form(...),
    code: str = Form(...),
    username: str = Form(...),
    password: str = Form(...),
    parent_center_id: int | None = Form(default=None),
    center_type: Literal["MASTER_CENTER", "SUB_CENTER"] = Form(default="SUB_CENTER"),
    files: list[UploadFile] = File(...),
):
    """Register Master Centers immediately and Sub-Centers under their selected Master."""
    ensure_center_schema()
    name, code, username = _validate_center_registration_fields(name, code, username, password)

    if center_type == "MASTER_CENTER":
        if parent_center_id is not None:
            raise HTTPException(status_code=400, detail="A Master Center cannot have a parent center.")
        registration_status = "APPROVED"
        account_role = "MASTER_CENTER"
        is_active = True
    else:
        if parent_center_id is None:
            raise HTTPException(status_code=400, detail="Choose the Master Center for this Sub-Center.")
        registration_status = "APPROVED"
        account_role = "CENTER_OFFICER"
        is_active = True

    # Reject common validation failures before the expensive biometric liveness
    # and embedding work. The same checks remain inside the write transaction
    # below to protect against concurrent registrations.
    registration_db_options = {"connect_timeout": 5, "options": "-c statement_timeout=10000"}
    try:
        with connect_database(**registration_db_options) as conn:
            duplicate = conn.execute(
                """SELECT EXISTS(SELECT 1 FROM exam_centers WHERE LOWER(code)=LOWER(%s)),
                          EXISTS(SELECT 1 FROM users WHERE LOWER(username)=LOWER(%s))""",
                (code, username),
            ).fetchone()
            if duplicate[0]:
                raise HTTPException(status_code=409, detail="Center code is already registered.")
            if duplicate[1]:
                raise HTTPException(status_code=409, detail="Username is already registered.")
            if parent_center_id is not None:
                parent = conn.execute(
                    """SELECT ec.id FROM exam_centers ec
                       WHERE ec.id=%s AND ec.is_active=TRUE
                         AND EXISTS (SELECT 1 FROM users u WHERE u.center_id=ec.id
                                     AND u.role='MASTER_CENTER' AND u.is_active=TRUE)""",
                    (parent_center_id,),
                ).fetchone()
                if not parent:
                    raise HTTPException(status_code=404, detail="Choose the Master Center for this Sub-Center.")
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Center registration preflight failed (%s).", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Could not validate center registration. Please try again.") from exc

    try:
        face_embedding = await asyncio.wait_for(
            _registration_face_embedding(files),
            timeout=CENTER_REGISTRATION_FACE_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError as exc:
        raise HTTPException(status_code=504, detail="Face verification timed out. No center account was created; please try again.") from exc

    try:
        with connect_database(**registration_db_options) as conn:
            registration_locks = sorted({
                int.from_bytes(hashlib.sha256(f"center-code:{code.casefold()}".encode("utf-8")).digest()[:8], "big", signed=True),
                int.from_bytes(hashlib.sha256(f"center-username:{username.casefold()}".encode("utf-8")).digest()[:8], "big", signed=True),
            })
            for registration_lock in registration_locks:
                conn.execute("SELECT pg_advisory_xact_lock(%s)", (registration_lock,))
            if parent_center_id is not None:
                parent = conn.execute(
                    """
                    SELECT ec.id FROM exam_centers ec
                    WHERE ec.id = %s AND ec.is_active = TRUE
                      AND EXISTS (
                          SELECT 1 FROM users u
                          WHERE u.center_id = ec.id AND u.role = 'MASTER_CENTER' AND u.is_active = TRUE
                      )
                    """,
                    (parent_center_id,),
                ).fetchone()
                if not parent:
                    raise HTTPException(status_code=404, detail="Choose an active Master Center.")

            duplicate = conn.execute(
                """
                SELECT EXISTS(SELECT 1 FROM exam_centers WHERE LOWER(code) = LOWER(%s)),
                       EXISTS(SELECT 1 FROM users WHERE LOWER(username) = LOWER(%s))
                """,
                (code, username),
            ).fetchone()
            if duplicate[0]:
                raise HTTPException(status_code=409, detail="Center code is already registered.")
            if duplicate[1]:
                raise HTTPException(status_code=409, detail="Username is already registered.")

            center = conn.execute(
                """
                INSERT INTO exam_centers
                    (name, code, parent_center_id, is_active, registration_status)
                VALUES (%s, %s, %s, %s, %s)
                RETURNING id
                """,
                (name, code, parent_center_id, is_active, registration_status),
            ).fetchone()
            center_id = center[0]
            user = conn.execute(
                """
                INSERT INTO users (username, password_hash, role, center_id, is_active, face_embedding)
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (username, hash_password(password), account_role, center_id, is_active, face_embedding),
            ).fetchone()
            user_id = user[0]
            conn.commit()
    except HTTPException:
        raise
    except psycopg.errors.UniqueViolation as exc:
        raise HTTPException(status_code=409, detail="Center code or username is already registered.") from exc
    except Exception as exc:
        logger.error("Center registration database transaction failed (%s).", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Center registration could not be saved. Please try again.") from exc

    audit.record(
        {
            "event": "MASTER_CENTER_REGISTERED" if center_type == "MASTER_CENTER" else "SUB_CENTER_REGISTERED",
            "actor": username,
            "center_id": center_id,
            "center_name": name,
            "center_code": code,
            "parent_center_id": parent_center_id,
            "center_type": center_type,
        }
    )
    audit.record({"event": "FACE_ENROLLED", "actor": username, "center_id": center_id, "user_id": user_id})
    return {
        "message": (
            "Master Center and face registered. You can sign in now."
            if center_type == "MASTER_CENTER"
            else "Sub-Center and face registered under its selected Master Center. You can sign in now."
        ),
        "center_id": center_id,
        "status": registration_status,
    }


@app.post("/api/exam/generate")
def generate_question_paper(
    request: GenerateRequest,
    current_user=Depends(require_master_admin)
):
    ensure_question_bank_schema()
    bank = load_question_bank(request.bank_id, current_user)

    if not bank:
        raise HTTPException(
            404,
            "Question bank not found."
        )

    ensure_master_resource_access(bank, current_user)

    blueprint = {
        "number_of_questions": request.number_of_questions,
        "topics": list(dict.fromkeys(topic.strip() for topic in request.topics)),
        "bloom_distribution": request.bloom_distribution or None,
        "bloom_weights": settings.bloom_distribution_weights,
        "total_marks": request.total_marks,
    }
    try:
        selected_records = select_blueprint_questions(bank["questions"], blueprint)
        actual_distribution = {level: sum(1 for record in selected_records
                                          if record.get("bloom_level") == level)
                               for level in ("Remember", "Understand", "Apply", "Analyze", "Evaluate", "Create")}
        blueprint["bloom_distribution"] = actual_distribution
        if request.total_marks is not None:
            if any(record.get("marks") is None for record in selected_records):
                raise ValueError("Total marks cannot be validated because selected questions have no stored marks.")
            actual_marks = sum(record["marks"] for record in selected_records)
            if abs(actual_marks - request.total_marks) > 0.001:
                raise ValueError(f"Selected questions total {actual_marks:g} marks; requested {request.total_marks:g}.")

    except ValueError as e:
        raise HTTPException(400, str(e))

    selected_questions = [question["text"] for question in selected_records]
    selected_source_numbers = [question["source_number"] for question in selected_records]
    selected_question_ids = [question["question_id"] for question in selected_records]

    paper_id = uuid4().hex

    try:
        paper_store.create(
            paper_id, request.bank_id, current_user.get("center_id"),
            request.exam_name, blueprint, selected_records,
        )
    except Exception as exc:
        raise HTTPException(500, "Could not persist the generated paper.") from exc

    result = {
        "paper_id": paper_id,
        "exam_name": request.exam_name,
        "question_count": len(selected_questions),
    }
    if current_user.get("role") != "MASTER_CENTER":
        result["questions"] = [
            {
                "number": i + 1,
                "source_question": n,
                "question_id": record["question_id"],
                "bloom_level": record.get("bloom_level"),
                "topic": record.get("topic"),
                "marks": record.get("marks"),
                "text": q,
                "formatted": parse_question(q),
            }
            for i, (n, q, record) in enumerate(
                zip(selected_source_numbers, selected_questions, selected_records)
            )
        ]
    else:
        result["questions"] = []

    audit.record({
        "event": "PAPER_GENERATED",
        "actor": current_user.get("username"),
        "center_id": current_user.get("center_id"),
        "paper_id": paper_id,
        "bank_id": request.bank_id,
        "question_ids": selected_question_ids,
        "source_numbers": selected_source_numbers,
        "question_count": len(selected_question_ids),
        "exam_name": request.exam_name,
        "blueprint": blueprint,
        "generation_mode": "topic_and_bloom_blueprint",
    })
    return result


@app.post("/api/exam/bloom-distribution")
def preview_bloom_distribution(
    request: DistributionPreviewRequest,
    current_user=Depends(require_master_admin),
):
    ensure_question_bank_schema()
    bank = load_question_bank(request.bank_id, current_user)
    if not bank:
        raise HTTPException(404, "Question bank not found.")
    ensure_master_resource_access(bank, current_user)
    try:
        distribution = calculate_bloom_distribution(
            bank["questions"], request.number_of_questions,
            request.topics, settings.bloom_distribution_weights,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"number_of_questions": request.number_of_questions,
            "topics": request.topics, "bloom_distribution": distribution}


@app.get("/api/exam/generated-papers")
def list_generated_question_papers(current_user=Depends(require_master_admin)):
    ensure_question_bank_schema()
    all_centers = current_user.get("role") == "CONTROLLER"
    owner_center_id = None if all_centers else current_user.get("center_id")
    if not all_centers and not owner_center_id:
        raise HTTPException(status_code=403, detail="Account is not linked to a center.")
    return {"papers": paper_store.list_for_owner(owner_center_id, all_centers)}


@app.get("/api/exam/generated-papers/{paper_id}")
def get_generated_question_paper(paper_id: str, current_user=Depends(require_master_admin)):
    """Retrieve the persisted blueprint and selected question records."""
    ensure_question_bank_schema()
    paper = paper_store.get(
        paper_id,
        authorizer=lambda resource: ensure_master_resource_access(resource, current_user),
    )
    if not paper:
        raise HTTPException(status_code=404, detail="Generated paper not found.")
    ensure_master_resource_access(paper, current_user)
    return {
        "paper_id": paper["paper_id"],
        "bank_id": paper["bank_id"],
        "owner_center_id": paper["owner_center_id"],
        "exam_name": paper["exam_name"],
        "blueprint": paper["blueprint"],
        "selected_question_ids": paper["selected_question_ids"],
        "status": paper["status"],
        "questions": paper["questions"],
    }


@app.post("/api/exam/{paper_id}/generate-pdf")
def generate_question_paper_pdf(
    paper_id: str,
    current_user=Depends(require_master_admin)
):
    if current_user.get("role") == "MASTER_CENTER":
        raise HTTPException(
            status_code=403,
            detail="Master Centers cannot generate or download an unencrypted PDF.",
        )

    paper = load_generated_paper(paper_id, current_user)

    if not paper:
        raise HTTPException(
            404,
            "Generated paper not found."
        )

    ensure_master_resource_access(paper, current_user)

    ensure_master_resource_access(paper, current_user)

    return {
        "download_url": f"/api/exam/{paper_id}/download"
    }


@app.get("/api/exam/{paper_id}/download")
def download_pdf(
    paper_id: str,
    current_user=Depends(require_master_admin)
):
    if current_user.get("role") == "MASTER_CENTER":
        raise HTTPException(
            status_code=403,
            detail="Master Centers cannot download an unencrypted PDF.",
        )

    paper = load_generated_paper(paper_id, current_user)

    if not paper:
        raise HTTPException(
            404,
            "PDF has not been generated."
        )

    ensure_master_resource_access(paper, current_user)

    try:
        pdf_bytes = generate_pdf_bytes(paper["exam_name"], paper["questions"])
    except Exception:
        raise HTTPException(500, "PDF generation failed.")
    return Response(content=pdf_bytes, media_type="application/pdf", headers={
        "Content-Disposition": "attachment; filename=Suraksh_Question_Paper.pdf",
        "Cache-Control": "no-store, no-cache, must-revalidate, private",
        "Pragma": "no-cache", "X-Content-Type-Options": "nosniff",
    })


@app.post("/api/exam/{paper_id}/secure")
def secure_question_paper(
    paper_id: str,
    request: SecureRequest | None = None,
    current_user=Depends(require_master_admin)
):
    """Encrypt, hash, sign, wrap AES key, store, and audit a generated PDF."""

    paper = load_generated_paper(paper_id, current_user)

    if not paper:
        raise HTTPException(
            404,
            "Generated paper not found."
        )

    ensure_master_resource_access(paper, current_user)

    is_master_center = current_user.get("role") == "MASTER_CENTER"
    if paper.get("secured"):
        raise HTTPException(status_code=409, detail="This paper has already been encrypted and secured.")
    release_at = request.release_at if request and not is_master_center else None
    if is_master_center and request and request.release_at is not None:
        raise HTTPException(
            status_code=400,
            detail="Choose Sub-Center(s) in the release section after securing this paper.",
        )
    if release_at is not None:
        if release_at.tzinfo is None:
            raise HTTPException(
                status_code=400,
                detail="release_at must include a timezone",
            )
        if release_at <= datetime.now(timezone.utc):
            raise HTTPException(
                status_code=400,
                detail="release_at must be in the future",
            )

    try:
        plain_bytes = generate_pdf_bytes(paper["exam_name"], paper["questions"])

        encrypted_bytes, secure_metadata = security.secure_pdf(
            plain_bytes,
            paper_id,
            {
                "exam_name": paper["exam_name"],
                "question_count": len(paper["questions"]),
                "source_numbers": paper["source_numbers"],
            },
        )

        share_token = None if is_master_center else secrets.token_urlsafe(32)
        secure_metadata["release_at"] = (
            release_at.astimezone(timezone.utc).isoformat()
            if release_at
            else None
        )
        if share_token:
            secure_metadata["share_token_hash"] = hashlib.sha256(
                share_token.encode("utf-8")
            ).hexdigest()

        object_name = (
            f"{paper_id}/encrypted_question_paper.bin"
        )

        storage_ref = object_storage.put(
            object_name,
            encrypted_bytes
        )

        secure_metadata["storage_reference"] = storage_ref
        secure_metadata["object_name"] = object_name
        secure_metadata["owner_center_id"] = current_user.get("center_id")
        secure_metadata["blueprint"] = paper["blueprint"]
        secure_metadata["selected_question_ids"] = paper["selected_question_ids"]

        metadata_store.save(
            paper_id,
            paper["exam_name"],
            len(paper["questions"]),
            paper["source_numbers"],
            object_name,
            secure_metadata,
        )
        paper_store.update_security(paper_id, "SECURED", secure_metadata)

        audit_result = audit.record(
            {
                "event": "PAPER_SECURED",
                "actor": current_user.get("username"),
                "paper_id": paper_id,
                "sha256_hash": secure_metadata["sha256_hash"],
                "storage_reference": storage_ref,
                "release_at": secure_metadata["release_at"],
            }
        )

        return {
            "paper_id": paper_id,
            "status": "secured",
            "storage": object_storage.mode,
            "metadata": metadata_store.mode,
            "hash": secure_metadata["sha256_hash"],
            "encrypted_package_sha256": secure_metadata["sha256_hash"],
            "pdf_sha256_hash": secure_metadata["pdf_sha256_hash"],
            "pdf_keccak256_hash": secure_metadata["pdf_keccak256_hash"],
            "signature_algorithm": secure_metadata[
                "signature_algorithm"
            ],
            "encryption_algorithm": secure_metadata[
                "encryption_algorithm"
            ],
            "storage_reference": storage_ref,
            "release_at": secure_metadata["release_at"],
            "share_token": share_token,
            "audit": audit_result,
        }

    except Exception as exc:
        # The plaintext temporary file is retained on failure until secure storage
        # and metadata persistence both succeed, avoiding deletion of the only copy.
        raise HTTPException(
            500,
            "Security processing failed."
        )


def _get_shared_paper_record(paper_id: str, share_token: str | None):
    record = metadata_store.get(paper_id)
    if not record or not share_token:
        raise HTTPException(status_code=404, detail="Paper link is invalid or expired.")

    stored_hash = (record.get("metadata") or {}).get("share_token_hash")
    supplied_hash = hashlib.sha256(share_token.encode("utf-8")).hexdigest()
    if not stored_hash or not hmac.compare_digest(stored_hash, supplied_hash):
        raise HTTPException(status_code=404, detail="Paper link is invalid or expired.")

    return record


def _shared_release_at(metadata: dict) -> datetime | None:
    release_at_value = metadata.get("release_at")
    if not release_at_value:
        return None

    try:
        release_at = datetime.fromisoformat(release_at_value.replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=500, detail="Paper release schedule is invalid.") from exc

    if release_at.tzinfo is None:
        release_at = release_at.replace(tzinfo=timezone.utc)
    return release_at.astimezone(timezone.utc)


@app.get("/api/exam/{paper_id}/release-status")
def get_shared_release_status(
    paper_id: str,
    share_token: str | None = Header(default=None, alias="X-Paper-Share-Token"),
):
    record = _get_shared_paper_record(paper_id, share_token)
    release_at = _shared_release_at(record["metadata"])
    released = release_at is None or datetime.now(timezone.utc) >= release_at

    return {
        "paper_id": paper_id,
        "exam_name": record["exam_name"],
        "question_count": record["question_count"],
        "release_at": release_at.isoformat() if release_at else None,
        "time_locked": release_at is not None and not released,
        "released": released,
    }


@app.get("/api/exam/{paper_id}/shared-download")
def shared_paper_download(
    paper_id: str,
    share_token: str | None = Header(default=None, alias="X-Paper-Share-Token"),
):
    record = _get_shared_paper_record(paper_id, share_token)
    release_at = _shared_release_at(record["metadata"])

    if release_at is not None and datetime.now(timezone.utc) < release_at:
        seconds_remaining = max(
            1,
            int((release_at - datetime.now(timezone.utc)).total_seconds()),
        )
        audit.record(
            {
                "event": "SHARED_PAPER_ACCESS_BLOCKED",
                "paper_id": paper_id,
                "release_at": release_at.isoformat(),
                "reason": "TIME_LOCKED",
            }
        )
        raise HTTPException(
            status_code=423,
            detail=f"Paper is time-locked. Available in {seconds_remaining} seconds.",
        )

    try:
        encrypted_bytes = object_storage.get(record["storage_path"])
        pdf_bytes = security.decrypt_pdf(encrypted_bytes, record["metadata"])
        audit.record(
            {
                "event": "SHARED_PAPER_RELEASED",
                "paper_id": paper_id,
                "release_at": release_at.isoformat() if release_at else None,
            }
        )
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={
                "Content-Disposition": f"attachment; filename=ExamPaper_{paper_id}.pdf",
                "Cache-Control": "no-store",
            },
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail="Paper download failed.") from exc

@app.get("/api/controller/test")
def controller_test(
    current_user=Depends(require_role("CONTROLLER"))
):
    return {
        "message": "Controller access granted",
        "user": current_user
    }
@app.post("/api/controller/paper-assignments")
def assign_paper_to_center(
    data: PaperAssignmentRequest,
    current_user=Depends(require_master_admin),
):
    ensure_center_schema()
    if data.release_at.tzinfo is None:
        raise HTTPException(
            status_code=400,
            detail="release_at must include timezone",
        )
    requested_center_ids = list(dict.fromkeys(
        data.center_ids or ([data.center_id] if data.center_id is not None else [])
    ))
    if not requested_center_ids:
        raise HTTPException(status_code=400, detail="Choose at least one Sub-Center.")

    with connect_database() as conn:
        allowed_center_ids = managed_center_ids(conn, current_user)

        paper = conn.execute(
            """
            SELECT paper_id, metadata
            FROM secure_papers
            WHERE paper_id = %s
            """,
            (data.paper_id,),
        ).fetchone()

        if not paper:
            raise HTTPException(
                status_code=404,
                detail="Secure paper not found",
            )
        if current_user.get("role") == "MASTER_CENTER":
            paper_metadata = paper[1] or {}
            if str(paper_metadata.get("owner_center_id")) != str(current_user.get("center_id")):
                raise HTTPException(status_code=403, detail="You can only release papers generated by your Master Center.")

        centers = conn.execute(
            """
            SELECT id, name, code
            FROM exam_centers
            WHERE id = ANY(%s)
              AND is_active = TRUE
            """,
            (requested_center_ids,),
        ).fetchall()

        if len(centers) != len(requested_center_ids):
            raise HTTPException(
                status_code=404,
                detail="One or more selected centers were not found or are inactive.",
            )
        center_by_id = {center[0]: center for center in centers}
        if any(center_id not in allowed_center_ids for center_id in requested_center_ids):
            raise HTTPException(status_code=403, detail="You can only assign papers within your center tree.")
        if current_user.get("role") == "MASTER_CENTER" and current_user.get("center_id") in requested_center_ids:
            raise HTTPException(status_code=403, detail="Choose Sub-Centers under your Master Center.")

        assignments = []
        for center_id in requested_center_ids:
            row = conn.execute(
                """
                INSERT INTO paper_assignments
                    (paper_id, center_id, release_at, status)
                VALUES (%s, %s, %s, 'SCHEDULED')
                RETURNING id, paper_id, center_id, release_at, status
                """,
                (data.paper_id, center_id, data.release_at),
            ).fetchone()
            assignments.append(row)

        conn.commit()

    for center_id in requested_center_ids:
        audit.record(
            {
                "event": "PAPER_ASSIGNED",
                "paper_id": data.paper_id,
                "center_id": center_id,
                "release_at": data.release_at.isoformat(),
                "assigned_by": current_user.get("username"),
                "actor": current_user.get("username"),
            }
        )

    assignment_items = [
        {
            "assignment_id": row[0],
            "paper_id": row[1],
            "center_id": row[2],
            "release_at": row[3],
            "status": row[4],
        }
        for row in assignments
    ]
    center_items = [
        {"id": center_by_id[center_id][0], "name": center_by_id[center_id][1], "code": center_by_id[center_id][2]}
        for center_id in requested_center_ids
    ]
    return {
        "message": f"Paper assigned to {len(assignment_items)} center(s).",
        "assignments": assignment_items,
        "assignment": assignment_items[0],
        "centers": center_items,
        "center": center_items[0],
    }


@app.get("/api/controller/centers")
def get_registered_centers(
    current_user=Depends(require_master_admin),
):
    ensure_center_schema()
    with connect_database() as conn:
        allowed_center_ids = sorted(managed_center_ids(conn, current_user))
        rows = conn.execute(
            """
            SELECT ec.id, ec.name, ec.code, ec.parent_center_id,
                   parent.name, ec.is_active, ec.created_at, ec.registration_status,
                   COALESCE(string_agg(DISTINCT u.username, ', '), '')
            FROM exam_centers ec
            LEFT JOIN exam_centers parent ON parent.id = ec.parent_center_id
            LEFT JOIN users u ON u.center_id = ec.id AND u.role IN ('CENTER_OFFICER', 'MASTER_CENTER')
            WHERE ec.id = ANY(%s)
            GROUP BY ec.id, parent.name
            ORDER BY ec.name
            """
            , (allowed_center_ids,)
        ).fetchall()
    return {
        "centers": [
            {
                "id": row[0],
                "name": row[1],
                "code": row[2],
                "parent_center_id": row[3],
                "parent_center_name": row[4],
                "is_active": row[5],
                "created_at": row[6],
                "registration_status": row[7],
                "officer_usernames": row[8],
            }
            for row in rows
        ]
    }


@app.get("/api/controller/secure-papers")
def get_secure_papers_for_assignment(
    current_user=Depends(require_master_admin),
):
    with connect_database() as conn:
        if current_user.get("role") == "MASTER_CENTER":
            rows = conn.execute(
                """
                SELECT paper_id, exam_name, question_count, created_at
                FROM secure_papers
                WHERE metadata->>'owner_center_id' = %s
                ORDER BY created_at DESC
                """,
                (str(current_user.get("center_id")),),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT paper_id, exam_name, question_count, created_at
                FROM secure_papers
                ORDER BY created_at DESC
                """
            ).fetchall()
    return {
        "papers": [
            {
                "paper_id": row[0],
                "exam_name": row[1],
                "question_count": row[2],
                "created_at": row[3],
            }
            for row in rows
        ]
    }


@app.get("/api/controller/paper-assignments")
def get_all_paper_assignments(
    current_user=Depends(require_master_admin),
):
    ensure_center_schema()
    with connect_database() as conn:
        allowed_center_ids = managed_center_ids(conn, current_user)
        rows = conn.execute(
            """
            SELECT pa.id, pa.paper_id, sp.exam_name, sp.question_count,
                   pa.center_id, ec.name, ec.code, ec.parent_center_id,
                   parent.name, pa.release_at, pa.status, pa.created_at
            FROM paper_assignments pa
            JOIN exam_centers ec ON ec.id = pa.center_id
            LEFT JOIN exam_centers parent ON parent.id = ec.parent_center_id
            LEFT JOIN secure_papers sp ON sp.paper_id = pa.paper_id
            ORDER BY pa.created_at DESC, pa.id DESC
            """
        ).fetchall()
    rows = [row for row in rows if row[4] in allowed_center_ids]
    return {
        "assignments": [
            {
                "assignment_id": row[0],
                "paper_id": row[1],
                "exam_name": row[2],
                "question_count": row[3],
                "center_id": row[4],
                "center_name": row[5],
                "center_code": row[6],
                "parent_center_id": row[7],
                "parent_center_name": row[8],
                "release_at": row[9],
                "status": row[10],
                "created_at": row[11],
            }
            for row in rows
        ]
    }


@app.get("/api/controller/audit-events")
def get_center_audit_events(
    center_id: int | None = None,
    limit: int = Query(default=300, ge=1, le=500),
    current_user=Depends(require_master_admin),
):
    """Show the full master audit or filter it to one center and its papers."""
    ensure_center_schema()
    with connect_database() as conn:
        allowed_center_ids = managed_center_ids(conn, current_user)
        center_rows = conn.execute(
            "SELECT id, name, code, parent_center_id FROM exam_centers"
        ).fetchall()
        assignment_rows = conn.execute(
            "SELECT paper_id, center_id FROM paper_assignments"
        ).fetchall()

    centers = {
        row[0]: {"name": row[1], "code": row[2], "parent_center_id": row[3]}
        for row in center_rows
    }
    if center_id is not None and center_id not in centers:
        raise HTTPException(status_code=404, detail="Exam center not found.")
    if center_id is not None and center_id not in allowed_center_ids:
        raise HTTPException(status_code=403, detail="You can only review audit events within your center tree.")

    visible_center_ids = {center_id} if center_id is not None else set()
    if center_id is not None:
        expanded = True
        while expanded:
            expanded = False
            for registered_id, center in centers.items():
                if center.get("parent_center_id") in visible_center_ids and registered_id in allowed_center_ids and registered_id not in visible_center_ids:
                    visible_center_ids.add(registered_id)
                    expanded = True

    paper_centers = {}
    for paper_id, assigned_center_id in assignment_rows:
        paper_centers.setdefault(paper_id, set()).add(assigned_center_id)

    filtered_events = []
    for event in audit.list_events(None):
        event_center_ids = set(paper_centers.get(event.get("paper_id"), set()))
        try:
            direct_center_id = int(event.get("center_id"))
        except (TypeError, ValueError):
            direct_center_id = None
        if direct_center_id is not None:
            event_center_ids.add(direct_center_id)
        if current_user.get("role") == "MASTER_CENTER":
            event_center_ids.intersection_update(allowed_center_ids)
            if not event_center_ids:
                continue
        if center_id is not None and not visible_center_ids.intersection(event_center_ids):
            continue

        item = dict(event)
        item["center_ids"] = sorted(event_center_ids)
        item["center_names"] = [
            centers[assigned_id]["name"]
            for assigned_id in sorted(event_center_ids)
            if assigned_id in centers
        ]
        filtered_events.append(item)

    filtered_events = filtered_events[:limit]

    return {
        "events": filtered_events,
        "center_id": center_id,
        "audit_source": "local audit mirror",
    }
@app.get("/api/exam/{paper_id}/security")
def get_security_metadata(
    paper_id: str,
    current_user=Depends(require_master_admin)
):
    record = metadata_store.get(paper_id)

    if not record:
        raise HTTPException(
            404,
            "Secure paper metadata not found."
        )

    ensure_master_resource_access(record, current_user)

    metadata = record["metadata"]

    return {
        "paper_id": paper_id,
        "exam_name": record["exam_name"],
        "encryption_algorithm": metadata[
            "encryption_algorithm"
        ],
        "hash_algorithm": metadata[
            "hash_algorithm"
        ],
        "signature_algorithm": metadata[
            "signature_algorithm"
        ],
        "key_version": metadata.get("key_version", 1),
        "sha256_hash": metadata[
            "sha256_hash"
        ],
        "pdf_sha256_hash": metadata.get("pdf_sha256_hash"),
        "pdf_keccak256_hash": metadata.get("pdf_keccak256_hash"),
        "storage_reference": metadata[
            "storage_reference"
        ],
    }


@app.post("/api/exam/{paper_id}/verify")
def verify_secure_paper(
    paper_id: str,
    current_user=Depends(require_master_admin)
):
    record = metadata_store.get(paper_id)

    if not record:
        raise HTTPException(
            404,
            "Secure paper metadata not found."
        )

    ensure_master_resource_access(record, current_user)

    try:
        encrypted_bytes = object_storage.get(
            record["storage_path"]
        )

        result = security.verify_package(
            encrypted_bytes,
            record["metadata"]
        )
        if result.get("valid"):
            security.decrypt_pdf(encrypted_bytes, record["metadata"])
            result["original_pdf_hashes_valid"] = bool(
                record["metadata"].get("pdf_sha256_hash")
                and record["metadata"].get("pdf_keccak256_hash")
            )

        audit.record(
            {
                "event": "PAPER_VERIFIED",
                "actor": current_user.get("username"),
                "paper_id": paper_id,
                "valid": result["valid"],
                "sha256_hash": record["metadata"].get(
                    "sha256_hash"
                ),
            }
        )

        return result

    except Exception as exc:
        raise HTTPException(
            500,
            "Verification failed."
        )


@app.get("/api/exam/{paper_id}/secure-download")
def secure_download(
    paper_id: str,
    current_user=Depends(require_master_admin)
):
    """Verify signature/hash, decrypt in memory, and return the PDF to an authorized caller."""

    if current_user.get("role") == "MASTER_CENTER":
        raise HTTPException(
            status_code=403,
            detail="Master Centers cannot download decrypted question papers.",
        )

    record = metadata_store.get(paper_id)

    if not record:
        raise HTTPException(
            404,
            "Secure paper not found."
        )

    ensure_master_resource_access(record, current_user)

    try:
        encrypted_bytes = object_storage.get(
            record["storage_path"]
        )

        pdf_bytes = security.decrypt_pdf(
            encrypted_bytes,
            record["metadata"]
        )

        audit.record(
            {
                "event": "PAPER_DECRYPTED_FOR_DOWNLOAD",
                "actor": current_user.get("username"),
                "paper_id": paper_id,
            }
        )

        return Response(content=pdf_bytes, media_type="application/pdf", headers={
            "Content-Disposition": "attachment; filename=Suraksh_Question_Paper.pdf",
            "Cache-Control": "no-store, no-cache, must-revalidate, private",
            "Pragma": "no-cache", "X-Content-Type-Options": "nosniff",
        })

    except Exception:
        raise HTTPException(
            500,
            "Secure download failed."
        )


@app.get(
    "/api/exam/{paper_id}/timed-release",
    response_class=Response,
    responses={
        200: {
            "content": {
                "application/json": {},
                "application/pdf": {}
            },
            "description": "Encrypted package before release, decrypted PDF at release time"
        }
    }
)
def timed_release_download(
    paper_id: str,
    current_user=Depends(require_role("CENTER_OFFICER")),
    monitoring_session: str | None = Header(default=None, alias="X-Face-Monitor-Session"),
):

    # 1. Get paper from secure_papers
    with connect_database() as conn:
        paper_row = conn.execute(
            """
            SELECT paper_id, storage_path, metadata
            FROM secure_papers
            WHERE paper_id = %s
            """,
            (paper_id,)
        ).fetchone()

    if not paper_row:
        record_local_security_event(
            {
                "event": "PAPER_ACCESS_DENIED",
                "actor": current_user.get("username"),
                "center_id": current_user.get("center_id"),
                "paper_id": paper_id,
                "reason": "PAPER_NOT_FOUND",
            }
        )
        raise HTTPException(
            status_code=404,
            detail="Secure paper metadata not found."
        )

    paper_id_db, storage_path, metadata_json = paper_row

    record = {
        "paper_id": paper_id_db,
        "storage_path": storage_path,
        "metadata": metadata_json,
    }

    # 2. Check center assignment
    center_id = current_user.get("center_id")

    with connect_database() as conn:
        assignment = conn.execute(
            """
            SELECT release_at, status
            FROM paper_assignments
            WHERE paper_id = %s
              AND center_id = %s
            ORDER BY id DESC
            LIMIT 1
            """,
            (paper_id, center_id)
        ).fetchone()

    if not assignment:
        record_local_security_event(
            {
                "event": "PAPER_ACCESS_DENIED",
                "actor": current_user.get("username"),
                "center_id": center_id,
                "paper_id": paper_id,
                "reason": "NOT_ASSIGNED_TO_CENTER",
            }
        )
        raise HTTPException(
            status_code=403,
            detail="Paper is not assigned to this center"
        )

    release_at, status = assignment

    # Return only the ciphertext package before release. The AES key stays server-side.
    encrypted_bytes = object_storage.get(record["storage_path"])
    # 3. Release-time check
    now = datetime.now(timezone.utc)

    if release_at.tzinfo is None:
        release_at = release_at.replace(tzinfo=timezone.utc)

    if now < release_at:
        seconds_remaining = int(
            (release_at - now).total_seconds()
        )

        verification = security.verify_package(encrypted_bytes, record["metadata"])
        if not verification["valid"]:
            raise HTTPException(status_code=500, detail="Encrypted paper integrity check failed.")

        record_local_security_event(
            {
                "event": "PAPER_ENCRYPTED_COPY_ACCESSED",
                "actor": current_user.get("username"),
                "center_id": center_id,
                "paper_id": paper_id,
                "release_at": release_at.isoformat(),
                "seconds_until_release": seconds_remaining,
            }
        )

        return Response(
            content=encrypted_bytes,
            media_type="application/json",
            headers={
                "Content-Disposition": "inline; filename=Suraksh_Encrypted_Question_Paper.json",
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    # 4. Decrypt only after the assigned release time.
    session = active_paper_monitoring.active(monitoring_session, paper_id, current_user.get("sub"))
    if not session:
        record_local_security_event({"event": "PAPER_MONITORING_FAILED", "actor": current_user.get("username"),
                      "center_id": current_user.get("center_id"), "paper_id": paper_id,
                      "reason": "INVALID_OR_EXPIRED_MONITORING_SESSION"})
        raise HTTPException(status_code=403, detail="Start and pass face monitoring before viewing this paper.")
    pdf_bytes = security.decrypt_pdf(
        encrypted_bytes,
        record["metadata"]
    )
    record_local_security_event({
        "event": "PAPER_RELEASED",
        "actor": current_user.get("username"),
        "paper_id": paper_id,
        "center_id": center_id,
        "release_at": release_at.isoformat(),
    })
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": "inline; filename=Suraksh_Question_Paper.pdf",
                 "Cache-Control": "no-store, no-cache, must-revalidate, private",
                 "Pragma": "no-cache", "X-Content-Type-Options": "nosniff"},
    )


@app.post("/api/exam/{paper_id}/monitoring/start")
async def start_paper_monitoring(
    request: Request,
    paper_id: str,
    files: list[UploadFile] = File(...),
    current_user=Depends(require_role("CENTER_OFFICER")),
):
    enforce_rate_limit(monitor_rate_limiter, f"monitor-start:{current_user.get('sub')}", request)
    if len(files) < 3:
        record_local_security_event({"event": "PAPER_MONITORING_FAILED", "actor": current_user.get("username"),
                      "paper_id": paper_id, "reason": "INSUFFICIENT_CAMERA_FRAMES"})
        raise HTTPException(status_code=400, detail="Three camera frames are required to start monitoring.")
    frames = [await frame.read() for frame in files[:5]]
    if any(not frame for frame in frames):
        record_local_security_event({"event": "PAPER_MONITORING_FAILED", "actor": current_user.get("username"),
                      "paper_id": paper_id, "reason": "CAMERA_CAPTURE_FAILED"})
        raise HTTPException(status_code=400, detail="Camera frame capture failed.")
    if any(len(frame) > 5 * 1024 * 1024 for frame in frames):
        record_local_security_event({"event": "PAPER_MONITORING_FAILED", "actor": current_user.get("username"),
                                     "paper_id": paper_id, "reason": "CAMERA_FRAME_TOO_LARGE"})
        raise HTTPException(status_code=413, detail="Camera frame exceeds the allowed size.")
    try:
        liveness = await run_in_threadpool(check_liveness, frames)
    except Exception:
        record_local_security_event({"event": "PAPER_MONITORING_FAILED", "actor": current_user.get("username"),
                                     "paper_id": paper_id, "reason": "CAMERA_OR_FRAME_PROCESSING_FAILED"})
        raise HTTPException(status_code=403, detail="Camera verification failed; paper access is blocked.")
    user_id = int(current_user["sub"])
    with connect_database() as conn:
        assignment = conn.execute(
            """SELECT pa.release_at FROM paper_assignments pa
               WHERE pa.paper_id = %s AND pa.center_id = %s
               ORDER BY pa.id DESC LIMIT 1""",
            (paper_id, current_user.get("center_id")),
        ).fetchone()
        face_row = conn.execute("SELECT face_embedding FROM users WHERE id = %s AND is_active = TRUE", (user_id,)).fetchone()
    if not assignment:
        raise HTTPException(status_code=403, detail="Paper is not assigned to this center.")
    release_at = assignment[0]
    if release_at.tzinfo is None:
        release_at = release_at.replace(tzinfo=timezone.utc)
    if datetime.now(timezone.utc) < release_at:
        raise HTTPException(status_code=423, detail="Paper is not released yet.")
    if not liveness.get("live") or not face_row or not face_row[0]:
        record_local_security_event({"event": "PAPER_MONITORING_DENIED", "actor": current_user.get("username"), "paper_id": paper_id,
                      "reason": liveness.get("reason", "FACE_NOT_ENROLLED")})
        raise HTTPException(status_code=403, detail="Face liveness verification failed or no face is enrolled.")
    try:
        encoding = await run_in_threadpool(encode_face, frames[-1])
        match = await run_in_threadpool(compare_faces, face_row[0], encoding)
    except ValueError:
        match = {"matched": False}
    if not match.get("matched"):
        record_local_security_event({"event": "PAPER_MONITORING_DENIED", "actor": current_user.get("username"), "paper_id": paper_id,
                      "reason": "REGISTERED_FACE_MISMATCH"})
        raise HTTPException(status_code=403, detail="Registered face did not match.")
    session_id = active_paper_monitoring.start(paper_id, current_user.get("sub"), current_user.get("center_id"))
    record_local_security_event({"event": "PAPER_MONITORING_STARTED", "actor": current_user.get("username"),
                  "center_id": current_user.get("center_id"), "paper_id": paper_id})
    return {"monitoring_session": session_id, "active": True}


@app.post("/api/exam/{paper_id}/monitoring/check")
async def check_paper_monitoring(
    request: Request,
    paper_id: str,
    file: UploadFile = File(...),
    current_user=Depends(require_role("CENTER_OFFICER")),
    monitoring_session: str | None = Header(default=None, alias="X-Face-Monitor-Session"),
):
    enforce_rate_limit(monitor_rate_limiter, f"monitor-check:{current_user.get('sub')}", request)
    session = active_paper_monitoring.active(monitoring_session, paper_id, current_user.get("sub"))
    if not session:
        record_local_security_event({"event": "PAPER_MONITORING_FAILED", "actor": current_user.get("username"),
                      "center_id": current_user.get("center_id"), "paper_id": paper_id,
                      "reason": "INVALID_OR_EXPIRED_MONITORING_SESSION"})
        raise HTTPException(status_code=403, detail="Paper monitoring session is invalid.")
    image_bytes = await file.read()
    if len(image_bytes) > 5 * 1024 * 1024:
        active_paper_monitoring.end(monitoring_session, paper_id, current_user.get("sub"))
        record_local_security_event({"event": "PAPER_MONITORING_FAILED", "actor": current_user.get("username"),
                                     "paper_id": paper_id, "reason": "CAMERA_FRAME_TOO_LARGE"})
        raise HTTPException(status_code=413, detail="Camera frame exceeds the allowed size.")
    failure_reason = "CAMERA_CAPTURE_FAILED"
    try:
        if not image_bytes:
            raise ValueError("empty")
        encoding = await run_in_threadpool(encode_face, image_bytes)
        failure_reason = "REGISTERED_FACE_MISMATCH"
        with connect_database() as conn:
            row = conn.execute("SELECT face_embedding FROM users WHERE id = %s AND is_active = TRUE", (int(current_user["sub"]),)).fetchone()
        result = await run_in_threadpool(compare_faces, row[0], encoding) if row and row[0] else {"matched": False}
    except ValueError as exc:
        failure_reason = "MULTIPLE_FACES_DETECTED" if "Multiple faces" in str(exc) else "UNKNOWN_OR_UNREADABLE_FACE"
        result = {"matched": False}
    except Exception:
        result = {"matched": False}
    if not result.get("matched"):
        active_paper_monitoring.end(monitoring_session, paper_id, current_user.get("sub"))
        record_local_security_event({"event": "PAPER_MONITORING_FAILED", "actor": current_user.get("username"),
                      "center_id": current_user.get("center_id"), "paper_id": paper_id,
                      "reason": failure_reason})
        raise HTTPException(status_code=403, detail="Camera unavailable or registered face mismatch; paper access paused.")
    if not active_paper_monitoring.touch(monitoring_session):
        record_local_security_event({"event": "PAPER_MONITORING_FAILED", "actor": current_user.get("username"),
                                     "center_id": current_user.get("center_id"), "paper_id": paper_id,
                                     "reason": "MONITORING_LEASE_EXPIRED"})
        raise HTTPException(status_code=403, detail="Paper monitoring session expired; re-verify to continue.")
    return {"active": True}


@app.post("/api/exam/{paper_id}/monitoring/failure")
def report_paper_monitoring_failure(
    paper_id: str,
    data: MonitoringFailureRequest,
    request: Request,
    current_user=Depends(require_role("CENTER_OFFICER")),
):
    """Accept a constrained browser camera failure report and revoke its lease."""
    enforce_rate_limit(monitor_rate_limiter, f"monitor-failure:{current_user.get('sub')}", request)
    with connect_database() as conn:
        assignment = conn.execute(
            "SELECT 1 FROM paper_assignments WHERE paper_id=%s AND center_id=%s LIMIT 1",
            (paper_id, current_user.get("center_id")),
        ).fetchone()
    if not assignment:
        raise HTTPException(status_code=403, detail="Paper is not assigned to this center.")
    lease_revoked = False
    if data.monitoring_session:
        lease_revoked = active_paper_monitoring.end(data.monitoring_session, paper_id, current_user.get("sub"))
    record_local_security_event({"event": "PAPER_MONITORING_FAILED", "actor": current_user.get("username"),
                                 "center_id": current_user.get("center_id"), "paper_id": paper_id,
                                 "reason": data.reason.upper()})
    return {"recorded": True, "paper_access": "blocked" if lease_revoked else "not_started"}


@app.get("/api/center-officer/test")
def center_officer_test(
    current_user=Depends(require_role("CENTER_OFFICER"))
):
    return {
        "message": "Center Officer access granted",
        "user": current_user
    }
@app.get("/api/center/exam-papers")
def get_center_exam_papers(
    current_user=Depends(require_role("CENTER_OFFICER"))
):
    center_id = current_user.get("center_id")

    if not center_id:
        raise HTTPException(
            status_code=400,
            detail="Center not assigned to this user"
        )

    with connect_database() as conn:
        rows = conn.execute(
            """
            SELECT
                pa.id,
                pa.paper_id,
                sp.exam_name,
                sp.question_count,
                pa.release_at,
                pa.status
            FROM paper_assignments pa
            LEFT JOIN secure_papers sp
                ON sp.paper_id = pa.paper_id
            WHERE pa.center_id = %s
            ORDER BY pa.release_at ASC
            """,
            (center_id,)
        ).fetchall()

    return {
        "center_id": center_id,
        "exam_papers": [
            {
                "assignment_id": row[0],
                "paper_id": row[1],
                "exam_name": row[2],
                "question_count": row[3],
                "release_at": row[4],
                "status": row[5],
            }
            for row in rows
        ],
    }
@app.post("/api/face/enroll")
async def enroll_face(
    request: Request,
    file: UploadFile = File(...),
    current_user=Depends(get_face_auth_context),
):
    enforce_rate_limit(face_rate_limiter, f"enroll:{current_user.get('sub')}", request)
    if current_user.get("token_use") == "preauth":
        session = pending_face_session(current_user)
        if not session or not session.get("live"):
            pending_face_sessions.pop(current_user.get("jti"), None)
            raise HTTPException(status_code=403, detail="Complete liveness verification before face enrollment.")
    allowed_roles = {"CONTROLLER", "MASTER_CENTER", "CENTER_OFFICER"}

    if current_user.get("role") not in allowed_roles:
        raise HTTPException(
            status_code=403,
            detail="Face enrollment is not allowed for this role",
        )

    try:
        image_bytes = await file.read()

        if not image_bytes:
            raise ValueError("No image received")

        face_encoding = await run_in_threadpool(encode_face, image_bytes)

    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        )

    user_id = current_user["sub"]

    with connect_database() as conn:
        result = conn.execute(
            """
            UPDATE users
            SET face_embedding = %s
            WHERE id = %s
            RETURNING username
            """,
            (
                json.dumps(face_encoding),
                int(user_id),
            ),
        ).fetchone()

        conn.commit()

    if not result:
        raise HTTPException(
            status_code=404,
            detail="User not found",
        )

    audit.record(
        {
            "event": "FACE_ENROLLED",
            "actor": current_user.get("username"),
            "center_id": current_user.get("center_id"),
            "user_id": user_id,
        }
    )

    return {
        "message": "Face enrolled successfully",
        "username": result[0],
        "role": current_user.get("role"),
    }
@app.post("/api/face/liveness")
async def verify_liveness(
    request: Request,
    files: list[UploadFile] = File(...),
    current_user=Depends(get_face_auth_context),
):
    enforce_rate_limit(face_rate_limiter, f"liveness:{current_user.get('sub')}", request)
    if current_user.get("role") not in {
        "CONTROLLER",
        "MASTER_CENTER",
        "CENTER_OFFICER",
    }:
        raise HTTPException(
            status_code=403,
            detail="Liveness verification is not allowed for this role",
        )

    if len(files) < 3:
        if current_user.get("token_use") == "preauth":
            record_preauth_failure(current_user, request, "INSUFFICIENT_LIVENESS_FRAMES")
            pending_face_sessions.pop(current_user.get("jti"), None)
        raise HTTPException(
            status_code=400,
            detail="At least 3 frames are required",
        )

    frame_bytes_list = []

    for file in files[:5]:
        image_bytes = await file.read()

        if not image_bytes:
            if current_user.get("token_use") == "preauth":
                record_preauth_failure(current_user, request, "EMPTY_LIVENESS_FRAME")
                pending_face_sessions.pop(current_user.get("jti"), None)
            raise HTTPException(
                status_code=400,
                detail="Empty camera frame received",
            )

        if len(image_bytes) > 5 * 1024 * 1024:
            if current_user.get("token_use") == "preauth":
                record_preauth_failure(current_user, request, "LIVENESS_FRAME_TOO_LARGE")
                pending_face_sessions.pop(current_user.get("jti"), None)
            record_local_security_event({"event": "LIVENESS_CHECK_FAILED", "actor": current_user.get("username"),
                                         "reason": "CAMERA_FRAME_TOO_LARGE"})
            raise HTTPException(status_code=413, detail="Camera frame exceeds the allowed size.")
        frame_bytes_list.append(image_bytes)

    try:
        result = await run_in_threadpool(check_liveness, frame_bytes_list)
    except Exception:
        if current_user.get("token_use") == "preauth":
            record_preauth_failure(current_user, request, "LIVENESS_PROCESSING_FAILED")
            pending_face_sessions.pop(current_user.get("jti"), None)
        record_local_security_event({"event": "LIVENESS_CHECK_FAILED", "actor": current_user.get("username"),
                                     "reason": "CAMERA_OR_FRAME_PROCESSING_FAILED"})
        raise HTTPException(status_code=400, detail="Liveness verification could not be completed.")

    if not result["live"]:
        if current_user.get("token_use") == "preauth":
            record_preauth_failure(current_user, request, "LIVENESS_REJECTED")
            pending_face_sessions.pop(current_user.get("jti"), None)
        record_local_security_event(
            {
                "event": "LIVENESS_CHECK_FAILED",
                "actor": current_user.get("username"),
                "center_id": current_user.get("center_id"),
                "reason": result["reason"],
            }
        )
        raise HTTPException(
            status_code=403,
            detail={
                "message": "Liveness verification failed",
                "reason": result["reason"],
                "movement_score": result.get("movement_score"),
            },
        )

    if current_user.get("token_use") == "preauth":
        session = pending_face_session(current_user)
        if not session:
            raise HTTPException(status_code=401, detail="Authentication session expired.")
        session["live"] = True

    return {
        "live": True,
        "message": "Liveness verification successful",
        "movement_score": result.get("movement_score"),
    }
@app.post("/api/face/verify")
async def verify_face(
    request: Request,
    file: UploadFile = File(...),
    current_user=Depends(get_face_auth_context),
):
    enforce_rate_limit(face_rate_limiter, f"verify:{current_user.get('sub')}", request)
    client_ip = request_client_ip(request)
    location_hash = trusted_location_hash(request)
    session = None
    if current_user.get("token_use") == "preauth":
        session = pending_face_session(current_user)
        if not session or not session.get("live"):
            pending_face_sessions.pop(current_user.get("jti"), None)
            raise HTTPException(status_code=403, detail="Complete liveness verification before face matching.")
    try:
        image_bytes = await file.read()
        if not image_bytes or len(image_bytes) > 5 * 1024 * 1024:
            raise ValueError("Invalid face capture")

        captured_encoding = await run_in_threadpool(encode_face, image_bytes)

    except Exception:
        if session:
            record_preauth_failure(current_user, request, "FACE_CAPTURE_FAILED")
            pending_face_sessions.pop(current_user.get("jti"), None)
        record_local_security_event({"event": "FACE_VERIFICATION_FAILED", "actor": current_user.get("username"),
                                     "reason": "CAPTURE_FAILED"})
        raise HTTPException(
            status_code=400, detail="Face verification could not be completed."
        )

    user_id = int(current_user["sub"])

    with connect_database() as conn:
        row = conn.execute(
            """
            SELECT face_embedding
            FROM users
            WHERE id = %s
              AND is_active = TRUE
            """,
            (user_id,),
        ).fetchone()

    if not row or not row[0]:
        if session:
            record_preauth_failure(current_user, request, "REGISTERED_FACE_MISSING")
        record_local_security_event(
            {
                "event": "FACE_NOT_ENROLLED",
                "actor": current_user.get("username"),
                "center_id": current_user.get("center_id"),
            }
        )
        raise HTTPException(
            status_code=400,
            detail="Face is not enrolled",
        )

    stored_encoding = row[0]

    try:
        result = await run_in_threadpool(compare_faces, stored_encoding, captured_encoding)
    except Exception:
        if session:
            record_preauth_failure(current_user, request, "FACE_MATCH_PROCESSING_FAILED")
            pending_face_sessions.pop(current_user.get("jti"), None)
        raise HTTPException(status_code=400, detail="Face verification could not be completed.")

    if not result["matched"]:
        if session:
            record_preauth_failure(current_user, request, "REGISTERED_FACE_MISMATCH")
            pending_face_sessions.pop(current_user.get("jti"), None)
        record_local_security_event(
            {
                "event": "FACE_VERIFICATION_FAILED",
                "actor": current_user.get("username"),
                "center_id": current_user.get("center_id"),
            }
        )
        raise HTTPException(
            status_code=403,
            detail="Face verification failed",
        )

    record_local_security_event(
        {
            "event": "FACE_VERIFIED",
            "actor": current_user.get("username"),
            "center_id": current_user.get("center_id"),
        }
    )

    response = {
        "verified": True,
        "message": "Face verification successful",
        "distance": result["distance"],
    }
    if session:
        location_changed_during_verification = bool(
            location_hash and session.get("trusted_location_hash") and
            location_hash != session.get("trusted_location_hash")
        )
        if client_ip != session.get("client_ip") or location_changed_during_verification:
            session["required_matches"] = max(2, session.get("required_matches", 1))
            session["risk_score"] = max(25, session.get("risk_score", 0))
            session["risk_level"] = "medium" if session.get("risk_level") == "low" else session.get("risk_level")
        session["matches"] = session.get("matches", 0) + 1
        if session["matches"] < session.get("required_matches", 1):
            response["verified"] = False
            response["additional_match_required"] = True
            response.pop("distance", None)
            return response
        with connect_database() as conn:
            persist_login_risk_event(conn, actor_hash=session["actor_hash"], user_id=user_id,
                ip_address=client_ip, outcome="SUCCESS", score=session["risk_score"],
                level=session["risk_level"], location_hash=location_hash or session.get("trusted_location_hash"))
            conn.commit()
        record_local_security_event({"event": "LOGIN_AUTHENTICATED", "actor_hash": session["actor_hash"],
                                     "risk_score": session["risk_score"], "risk_level": session["risk_level"]})
        pending_face_sessions.pop(current_user.get("jti"), None)
        response["access_token"] = create_access_token(
            user_id=user_id,
            username=current_user.get("username"),
            role=current_user.get("role"),
            center_id=current_user.get("center_id"),
            auth_ip_hash=auth_ip_hash(client_ip),
            actor_hash=session["actor_hash"],
            risk_level=session["risk_level"],
            trusted_location_hash=location_hash or session.get("trusted_location_hash"),
        )
    return response
