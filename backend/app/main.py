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
from fastapi import BackgroundTasks, FastAPI, HTTPException, Header, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, model_validator
import psycopg
from .services.face_service import (
    FaceServiceUnavailableError,
    check_liveness,
    compare_faces,
    detect_faces_with_meta,
    encode_face,
)
from .services.local_bloom_service import local_bloom_service
from .services.hybrid_bloom_service import ensure_hybrid_bloom_schema, hybrid_bloom_service
from fastapi import Depends
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from .services.auth import (
    verify_password,
    create_access_token,
    decode_access_token,
    hash_password,
)
from fastapi.responses import JSONResponse, RedirectResponse, Response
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
from .services.selector import get_question_availability, select_standard_questions
from .services.storage import SecureObjectStorage
from .services.schema import ensure_center_schema, ensure_question_bank_schema
from .services.question_bank_store import QuestionBankStore, QuestionBankInUseError
from .services.paper_store import GeneratedPaperStore
from .services.risk import assess_login_risk, required_face_matches
from .services.monitoring import PersistentPaperMonitoringSessions
from .services.database import connect_database
from .services.blockchain_service import BlockchainService, BlockchainVerificationError
from .services.rate_limit import SlidingWindowRateLimiter, DatabaseSlidingWindowRateLimiter
from .services.request_metadata import TrustedRequestMetadataMiddleware


ROOT = Path(settings.storage_dir)
ROOT.mkdir(parents=True, exist_ok=True)

(ROOT / "keys").mkdir(parents=True, exist_ok=True)


app = FastAPI(
    title="Suraksh Secure Question Paper System",
    version="4.0.0"
)


@app.exception_handler(FaceServiceUnavailableError)
async def handle_face_service_unavailable(_request: Request, exc: FaceServiceUnavailableError):
    return JSONResponse(status_code=503, content={"detail": str(exc)})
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
logger = logging.getLogger("suraksh.startup")
CENTER_REGISTRATION_FACE_TIMEOUT_SECONDS = 60.0


@app.on_event("startup")
async def initialize_application():
    ensure_question_bank_schema()
    if settings.bloom_model_preload:
        await run_in_threadpool(local_bloom_service.load)
    logger.info(
        "Suraksh started (environment=%s, bloom_model_ready=%s)",
        settings.app_env,
        local_bloom_service.is_ready,
    )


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
blockchain_service = BlockchainService()
question_bank_store = QuestionBankStore(content_crypto=security)
paper_store = GeneratedPaperStore(content_crypto=security)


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


def _load_readable_bank(bank_id: str, current_user=None, *, source_access=False):
    """Load a bank during multi-bank aggregation, skipping unreadable historical keys."""
    try:
        return load_question_bank(bank_id, current_user, source_access=source_access)
    except ValueError as exc:
        logger.warning("Skipping unreadable question bank %s during aggregation (%s).", bank_id, type(exc).__name__)
        return None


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
    bank_id: str | None = None
    number_of_questions: int = Field(ge=1, le=500)
    exam_name: str = Field(default="Question Paper", min_length=1, max_length=160)
    topics: list[str] = Field(default_factory=list, max_length=100)
    selected_question_ids: list[str] = Field(default_factory=list, max_length=500)
    allow_partial: bool = False
    total_marks: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def validate_blueprint(self):
        cleaned = [topic.strip() for topic in self.topics if topic.strip()]
        if len(set(topic.casefold() for topic in cleaned)) != len(cleaned):
            raise ValueError("topics must not contain duplicates.")
        return self


class UserStatusUpdateRequest(BaseModel):
    is_active: bool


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
            if (blockchain_service.enabled or settings.fabric_audit_url)
            else "local-audit-fallback"
        ),
        "max_upload_size_bytes": settings.max_upload_size_bytes,
    }


class BloomClassifyRequest(BaseModel):
    questions: list[str] = Field(min_length=1, max_length=128)
    batch_size: int | None = Field(default=None, ge=1, le=64)


@app.get("/api/model/health")
def model_health():
    """Return local Jrine/blooms model status and runtime metrics (zero secrets)."""
    return local_bloom_service.health()


@app.get("/api/model/ready")
def model_ready():
    """Readiness probe: HTTP 200 when the local Bloom model is loaded once and ready."""
    info = local_bloom_service.health()
    if not info["ready"]:
        return Response(
            content=json.dumps({"ready": False, "status": info["status"], "error": info["error"]}),
            status_code=503,
            media_type="application/json",
            headers={"Cache-Control": "no-store"},
        )
    return {
        "ready": True,
        "status": "ready",
        "model_id": info["model_id"],
        "device": info["device"],
        "load_count": info["load_count"],
        "load_time_ms": info["load_time_ms"],
    }


@app.post("/api/model/classify")
async def model_classify_batch(
    payload: BloomClassifyRequest,
    current_user=Depends(get_current_user),
):
    """Run offline batch Bloom-level inference using the singleton Jrine/blooms model."""
    if current_user.get("role") not in {"CONTROLLER", "MASTER_CENTER", "CENTER_OFFICER"}:
        raise HTTPException(status_code=403, detail="Access denied.")
    import time as _time
    t0 = _time.perf_counter()
    try:
        predictions = await run_in_threadpool(
            local_bloom_service.predict_batch,
            payload.questions,
            payload.batch_size,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    elapsed_ms = round((_time.perf_counter() - t0) * 1000.0, 2)
    info = local_bloom_service.health()
    return {
        "model_id": info["model_id"],
        "device": info["device"],
        "count": len(predictions),
        "inference_ms": elapsed_ms,
        "predictions": predictions,
    }


@app.get("/api/dashboard/summary")
def get_dashboard_summary(current_user=Depends(get_current_user)):
    """Return strictly tenant-scoped dashboard metrics (zero AI classification fields)."""
    ensure_question_bank_schema()
    role = current_user.get("role")
    if role not in {"CONTROLLER", "MASTER_CENTER", "CENTER_OFFICER"}:
        raise HTTPException(status_code=403, detail="Access denied.")
    banks = list_question_banks(current_user)
    bank_ids = [b["bank_id"] for b in banks]
    extracted_questions = question_bank_store.count_questions_for_banks(bank_ids)
    generated_count = 0
    secured_count = 0
    centers_count = 0
    recent_papers = []
    if role in {"CONTROLLER", "MASTER_CENTER"}:
        all_centers = role == "CONTROLLER"
        owner_center_id = None if all_centers else current_user.get("center_id")
        papers = paper_store.list_for_owner(owner_center_id, all_centers, limit=500)
        generated_count = len(papers)
        secured_count = sum(1 for item in papers if item.get("status") == "SECURED")
        recent_papers = papers[:6]
        with connect_database() as conn:
            centers_count = len(managed_center_ids(conn, current_user))
    return Response(
        content=json.dumps({
            "role": role,
            "banks_count": len(banks),
            "uploaded_documents_count": len(banks),
            "extracted_questions": extracted_questions,
            "generated_papers": generated_count,
            "secured_papers": secured_count,
            "centers_count": centers_count,
            "recent_uploads": banks[:6],
            "recent_papers": recent_papers,
        }, default=str),
        media_type="application/json",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "Pragma": "no-cache",
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.get("/api/question-bank/availability")
def get_aggregate_availability(
    bank_id: str | None = Query(default=None),
    topics: list[str] = Query(default=[]),
    current_user=Depends(get_current_user),
):
    """Return available extracted question count using SQL metadata only (no RSA decryption)."""
    ensure_question_bank_schema()
    if bank_id and bank_id.upper() != "ALL":
        meta = load_question_bank_metadata(bank_id, current_user)
        if not meta:
            raise HTTPException(404, "Question bank not found.")
        ensure_question_bank_source_access(meta, current_user)
        avail = question_bank_store.get_availability_for_banks([bank_id], topics)
        return Response(
            content=json.dumps({
                "bank_id": bank_id,
                "filename": meta["filename"],
                **avail,
            }, default=str),
            media_type="application/json",
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )

    visible_banks = list_question_banks(current_user)
    bank_ids = [b["bank_id"] for b in visible_banks]
    avail = question_bank_store.get_availability_for_banks(bank_ids, topics)
    return Response(
        content=json.dumps({
            "bank_id": "ALL",
            "filename": "All available question banks",
            "banks_count": len(visible_banks),
            "skipped_unreadable_banks": 0,
            **avail,
        }, default=str),
        media_type="application/json",
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


@app.get("/api/question-bank/library")
def get_question_library(
    bank_id: str | None = Query(default=None),
    topic: str | None = Query(default=None),
    bloom_level: str | None = Query(default=None),
    search: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=250),
    offset: int = Query(default=0, ge=0),
    current_user=Depends(get_current_user),
):
    """Tenant-scoped searchable Question Library containing actual extracted questions."""
    ensure_question_bank_schema()
    visible_banks = list_question_banks(current_user)
    if bank_id and bank_id.upper() != "ALL":
        visible_banks = [b for b in visible_banks if b["bank_id"] == bank_id]
        if not visible_banks:
            meta = question_bank_store.get_bank_metadata(bank_id)
            if meta:
                ensure_question_bank_source_access(meta, current_user)
            raise HTTPException(status_code=404, detail="Question bank not found.")
    topics_set = set()
    items = []
    skipped_unreadable = 0
    single_bank_requested = bool(bank_id and bank_id.upper() != "ALL")
    topic_q = (topic or "").strip().casefold()
    bloom_q = (bloom_level or "").strip().casefold()
    search_q = (search or "").strip().casefold()
    try:
        cls_map = hybrid_bloom_service.get_question_classifications_map([b["bank_id"] for b in visible_banks])
    except Exception:
        cls_map = {}
    for b in visible_banks:
        loaded = (
            load_question_bank(b["bank_id"], current_user, source_access=True)
            if single_bank_requested
            else _load_readable_bank(b["bank_id"], current_user, source_access=True)
        )
        if not loaded:
            if not single_bank_requested:
                skipped_unreadable += 1
            continue
        for q in loaded["questions"]:
            if q.get("topic"):
                topics_set.add(str(q["topic"]).strip())
            if topic_q and str(q.get("topic") or "").strip().casefold() != topic_q:
                continue
            if (
                search_q
                and search_q not in str(q.get("text") or "").casefold()
                and search_q not in str(q.get("topic") or "").casefold()
                and search_q not in str(b["filename"]).casefold()
            ):
                continue
            cls = cls_map.get((b["bank_id"], q["question_id"])) or {}
            q_bloom = cls.get("bloom_level")
            if bloom_q and str(q_bloom or "").strip().casefold() != bloom_q:
                continue
            items.append({
                "bank_id": b["bank_id"],
                "bank_filename": b["filename"],
                "question_id": q["question_id"],
                "source_number": q["source_number"],
                "source_reference": q.get("source_reference") or {},
                "text": q["text"],
                "formatted": q.get("formatted") or {},
                "topic": q.get("topic"),
                "marks": q.get("marks"),
                "unit": q.get("unit"),
                "bloom_level": q_bloom,
                "bloom_confidence": cls.get("bloom_confidence"),
                "classification_status": cls.get("classification_status"),
            })
    total = len(items)
    sliced = items[offset:offset + limit]
    return Response(
        content=json.dumps({
            "total": total,
            "limit": limit,
            "offset": offset,
            "skipped_unreadable_banks": skipped_unreadable,
            "topics": sorted(topics_set),
            "questions": sliced,
        }, default=str),
        media_type="application/json",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "Pragma": "no-cache",
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.get("/api/auth/me")
def get_me(current_user=Depends(get_current_user)):
    return {
        "user": current_user
    }
@app.post("/api/question-bank/upload")
async def upload_question_bank(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    current_user=Depends(require_master_admin),
):
    if not file.filename:
        raise HTTPException(400, "No file selected.")

    ext = Path(file.filename).suffix.lower()
    if ext not in [".pptx", ".pdf"]:
        raise HTTPException(400, "Only PPTX and PDF files are supported.")

    bank_id = uuid4().hex
    file_bytes = await file.read()
    if not file_bytes:
        raise HTTPException(400, "Uploaded file is empty.")
    max_bytes = int(getattr(settings, "max_upload_size_bytes", 25 * 1024 * 1024))
    if len(file_bytes) > max_bytes:
        raise HTTPException(413, f"File exceeds the maximum allowed size ({max_bytes // (1024 * 1024)} MB).")

    source_sha256 = hashlib.sha256(file_bytes).hexdigest()
    try:
        ensure_question_bank_schema()
    except Exception as exc:
        raise HTTPException(503, "Could not prepare question-bank storage.") from exc

    # Same-center duplicate detection via SHA-256 content hash. Cross-center matches
    # are never revealed to another center.
    try:
        dup = question_bank_store.find_duplicate_by_sha256(source_sha256, current_user.get("center_id"))
    except Exception:
        dup = {"same_center": None, "cross_center_match": False}
    if dup.get("same_center"):
        existing = dup["same_center"]
        audit.record_local({
            "event": "QUESTION_BANK_DUPLICATE_DETECTED",
            "actor": current_user.get("username"),
            "center_id": current_user.get("center_id"),
            "existing_bank_id": existing["bank_id"],
            "source_sha256": source_sha256,
        })
        return Response(
            content=json.dumps({
                "code": "SAME_CENTER_DUPLICATE",
                "detail": f"This document was already uploaded in your center as '{existing['filename']}'. Open or delete the existing bank before uploading it again.",
                "existing_bank": existing,
            }, default=str),
            status_code=409,
            media_type="application/json",
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )

    try:
        raw, questions = extract_questions_from_bytes(file_bytes, file.filename)
    except Exception as e:
        raise HTTPException(400, f"Could not process file: {e}")

    if not questions:
        raise HTTPException(
            400,
            "No numbered questions were detected. Use formats such as 1., 2., 3. ...",
        )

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
        "status": "COMPLETE",
        "question_count": len(questions),
    }
    try:
        question_bank_store.create_bank(
            bank_id=bank_id,
            owner_center_id=current_user.get("center_id"),
            filename=file.filename,
            source_path=source_reference,
            source_sha256=source_sha256,
            questions=questions,
            source_security_metadata=source_security_metadata,
        )
    except Exception as exc:
        raise HTTPException(500, "Could not persist the uploaded question bank.") from exc

    question_banks[bank_id] = bank
    audit.record_local({
        "event": "QUESTION_BANK_UPLOADED",
        "actor": current_user.get("username"),
        "center_id": current_user.get("center_id"),
        "bank_id": bank_id,
        "filename": file.filename,
        "question_count": len(questions),
    })

    classification_batch_id = None
    classification_status = "NOT_STARTED"
    try:
        batch = hybrid_bloom_service.create_batch(
            bank_id=bank_id,
            owner_center_id=current_user.get("center_id"),
            requested_by=str(current_user.get("username") or "system"),
            total_questions=len(questions),
        )
        classification_batch_id = batch["batch_id"]
        classification_status = "RUNNING"
        background_tasks.add_task(
            hybrid_bloom_service.run_batch,
            batch_id=batch["batch_id"],
            bank_id=bank_id,
            owner_center_id=current_user.get("center_id"),
            questions=questions,
            requested_by=str(current_user.get("username") or "system"),
            only_pending=True,
        )
    except Exception as exc:
        logger.warning("Could not start automatic Bloom classification for %s (%s).", bank_id, type(exc).__name__)

    return {
        "bank_id": bank_id,
        "filename": file.filename,
        "question_count": len(questions),
        "status": "COMPLETE",
        "classification_status": classification_status,
        "classification_batch_id": classification_batch_id,
        "questions": questions,
    }


@app.get("/api/question-bank/{bank_id}/classification-progress")
def get_bank_classification_progress(bank_id: str, current_user=Depends(get_current_user)):
    """Return live local Bloom classification progress and per-question results for one bank."""
    ensure_question_bank_schema()
    meta = load_question_bank_metadata(bank_id, current_user)
    if not meta:
        raise HTTPException(status_code=404, detail="Question bank not found.")
    ensure_question_bank_source_access(meta, current_user)
    summary = hybrid_bloom_service.get_bank_classification_summary(
        bank_id,
        total_questions=int(meta.get("question_count") or 0),
    )
    cls_map = hybrid_bloom_service.get_question_classifications_map([bank_id])
    return {
        **summary,
        "filename": meta["filename"],
        "results": [
            {
                "question_id": qid,
                "bloom_level": info["bloom_level"],
                "local_confidence": info["bloom_confidence"],
                "bloom_scores": info["bloom_scores"],
                "status": info["classification_status"],
            }
            for (_bid, qid), info in cls_map.items()
        ],
    }


@app.post("/api/question-bank/preview")
async def preview_question_bank(
    file: UploadFile = File(...),
    current_user=Depends(require_master_admin),
):
    """Preview extracted questions before saving."""
    if not file.filename or Path(file.filename).suffix.lower() not in {".pdf", ".pptx"}:
        raise HTTPException(400, "Only PDF and PPTX files are supported.")
    data = await file.read()
    source_sha256 = hashlib.sha256(data).hexdigest()
    try:
        _, questions, report = extract_questions_with_diagnostics_from_bytes(data, file.filename)
    except Exception as exc:
        raise HTTPException(400, "Could not extract readable text from this document.") from exc
    report["question_count"] = len(questions)
    return {
        "filename": Path(file.filename).name,
        "report": report,
        "source_sha256": source_sha256,
        "questions": [
            {
                "source_number": q["source_number"],
                "source_reference": q["source_reference"],
                "text": q["text"],
                "topic": q.get("topic"),
            }
            for q in questions
        ],
    }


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
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "Pragma": "no-cache",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": f'attachment; filename="{safe_filename}"',
        },
    )


@app.get("/api/question-bank/{bank_id}/questions")
def get_questions(bank_id: str, current_user=Depends(get_current_user)):
    ensure_question_bank_schema()
    bank = load_question_bank(bank_id, current_user, source_access=True)
    if not bank:
        raise HTTPException(404, "Question bank not found.")
    ensure_question_bank_source_access(bank, current_user)
    return Response(
        content=json.dumps({
            "bank_id": bank["bank_id"],
            "filename": bank["filename"],
            "count": len(bank["questions"]),
            "status": "COMPLETE",
            "questions": bank["questions"],
        }, default=str),
        media_type="application/json",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "Pragma": "no-cache",
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.delete("/api/question-bank/{bank_id}/questions/{question_id}")
def delete_single_question(
    bank_id: str,
    question_id: str,
    current_user=Depends(require_master_admin),
):
    """Delete an individual question inside an authorized question bank."""
    ensure_question_bank_schema()
    is_controller = current_user.get("role") == "CONTROLLER"
    try:
        deleted = question_bank_store.delete_question(
            bank_id,
            question_id,
            current_user.get("center_id"),
            is_controller=is_controller,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if deleted is None:
        raise HTTPException(status_code=404, detail="Question bank not found.")
    if not deleted:
        raise HTTPException(status_code=404, detail="Question not found.")
    audit.record_local({
        "event": "QUESTION_DELETED",
        "actor": current_user.get("username"),
        "center_id": current_user.get("center_id"),
        "bank_id": bank_id,
        "question_id": question_id,
    })
    return {"deleted": True, "bank_id": bank_id, "question_id": question_id}


@app.get("/api/question-bank/{bank_id}/availability")
def get_bank_availability(
    bank_id: str,
    topics: list[str] = Query(default=[]),
    current_user=Depends(get_current_user),
):
    """Return available valid extracted question count for this bank."""
    ensure_question_bank_schema()
    bank = load_question_bank(bank_id, current_user, source_access=True)
    if not bank:
        raise HTTPException(404, "Question bank not found.")
    ensure_question_bank_source_access(bank, current_user)
    availability = get_question_availability(bank["questions"], topics)
    return Response(
        content=json.dumps({
            "bank_id": bank_id,
            "filename": bank["filename"],
            **availability,
        }, default=str),
        media_type="application/json",
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


@app.get("/api/question-bank")
def list_question_banks_api(current_user=Depends(get_current_user)):
    """List metadata for banks visible to this controller or exact-center user."""
    ensure_question_bank_schema()
    banks = list_question_banks(current_user)
    try:
        summaries = hybrid_bloom_service.get_bank_summaries_map([b["bank_id"] for b in banks])
        enriched = [{**b, **summaries.get(b["bank_id"], {})} for b in banks]
    except Exception:
        enriched = banks
    return Response(
        content=json.dumps({"banks": enriched}, default=str),
        media_type="application/json",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache",
                 "X-Content-Type-Options": "nosniff"},
    )


@app.delete("/api/question-bank/{bank_id}")
def delete_question_bank(bank_id: str, current_user=Depends(get_current_user)):
    """Delete only the authenticated Master Center's unused question bank."""
    if current_user.get("role") != "MASTER_CENTER" or not current_user.get("center_id"):
        raise HTTPException(status_code=403, detail="Only a linked Master Center can delete its question banks.")
    ensure_question_bank_schema()
    bank = question_bank_store.get_bank_metadata(bank_id)
    if not bank:
        raise HTTPException(status_code=404, detail="Question bank not found.")
    ensure_master_resource_access(bank, current_user)

    storage_prefix = f"{object_storage.mode.split('-')[0]}://{object_storage.bucket}/"
    source_reference = bank.get("path")
    if not isinstance(source_reference, str) or not source_reference.startswith(storage_prefix):
        raise HTTPException(status_code=409, detail="This question bank's source is not in managed storage and cannot be safely deleted.")

    def managed_object_name(reference):
        if not isinstance(reference, str) or not reference.startswith(storage_prefix):
            raise ValueError("Question-bank source is not in managed storage.")
        return reference[len(storage_prefix):]

    def read_source(reference):
        managed_object_name(reference)
        try:
            return object_storage.get_reference(reference)
        except FileNotFoundError:
            return None
        except Exception as exc:
            response = getattr(exc, "response", None)
            if response is not None and getattr(response, "status_code", None) == 404:
                return None
            raise

    def delete_source(reference):
        try:
            object_storage.delete(managed_object_name(reference))
        except Exception as exc:
            response = getattr(exc, "response", None)
            if response is None or getattr(response, "status_code", None) != 404:
                raise

    def restore_source(reference, encrypted_source):
        object_storage.put(
            managed_object_name(reference), encrypted_source,
            content_type="application/vnd.suraksh.encrypted-source",
        )

    audit.record_local({
        "event": "QUESTION_BANK_DELETE_REQUESTED",
        "actor": current_user.get("username"),
        "center_id": current_user.get("center_id"),
        "bank_id": bank_id,
    })
    try:
        deleted = question_bank_store.delete_bank(
            bank_id, current_user["center_id"], read_source=read_source,
            delete_source=delete_source, restore_source=restore_source,
        )
    except QuestionBankInUseError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Could not safely delete this question bank. Please retry.") from exc
    if deleted is None:
        raise HTTPException(status_code=404, detail="Question bank not found.")

    question_banks.pop(bank_id, None)
    audit.record_local({
        "event": "QUESTION_BANK_DELETED",
        "actor": current_user.get("username"),
        "center_id": current_user.get("center_id"),
        "bank_id": bank_id,
    })
    return {"deleted": True, "bank_id": bank_id, "message": "Question bank deleted."}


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
    current_user=Depends(require_master_admin),
):
    """Generate a question paper from one bank or all authorized question banks."""
    ensure_question_bank_schema()
    use_all_banks = not request.bank_id or request.bank_id.strip().upper() == "ALL"

    if use_all_banks:
        visible_banks = [
            b for b in list_question_banks(current_user)
            if current_user.get("role") == "CONTROLLER"
            or str(b.get("owner_center_id")) == str(current_user.get("center_id"))
        ]
        if not visible_banks:
            raise HTTPException(404, "No accessible question banks found.")
        candidate_questions = []
        primary_bank_id = None
        skipped_unreadable = 0
        for b in visible_banks:
            loaded = _load_readable_bank(b["bank_id"], current_user)
            if loaded:
                if primary_bank_id is None:
                    primary_bank_id = b["bank_id"]
                candidate_questions.extend(loaded["questions"])
            else:
                skipped_unreadable += 1
        if primary_bank_id is None:
            raise HTTPException(400, "No readable question banks are available for paper generation.")
    else:
        bank = load_question_bank(request.bank_id, current_user)
        if not bank:
            raise HTTPException(404, "Question bank not found.")
        ensure_master_resource_access(bank, current_user)
        # Gate paper generation while automatic Bloom classification is still running or incomplete.
        try:
            cls_summary = hybrid_bloom_service.get_bank_classification_summary(
                request.bank_id,
                total_questions=len(bank.get("questions") or []),
            )
            if not cls_summary["ready_for_paper_generation"]:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Bloom classification is still {cls_summary['status'].lower()} "
                        f"({cls_summary['classified_count']}/{cls_summary['total_questions']} done). "
                        "Wait for classification to complete before generating a question paper."
                    ),
                )
        except HTTPException:
            raise
        except Exception as exc:
            logger.warning("Skipping classification gate lookup for %s (%s).", request.bank_id, type(exc).__name__)
        candidate_questions = bank["questions"]
        primary_bank_id = request.bank_id

    topics_clean = list(dict.fromkeys(topic.strip() for topic in request.topics if topic.strip()))
    blueprint = {
        "number_of_questions": request.number_of_questions,
        "topics": topics_clean,
        "source_mode": "ALL_BANKS" if use_all_banks else "SINGLE_BANK",
        "allow_partial": bool(request.allow_partial),
        "selected_question_ids": request.selected_question_ids or [],
        "total_marks": request.total_marks,
    }
    try:
        selected_records = select_standard_questions(candidate_questions, blueprint)
        blueprint["number_of_questions"] = len(selected_records)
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
    paper_bank_id = selected_records[0].get("bank_id") or primary_bank_id

    paper_id = uuid4().hex
    try:
        paper_store.create(
            paper_id, paper_bank_id, current_user.get("center_id"),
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
        try:
            gen_cls_map = hybrid_bloom_service.get_question_classifications_map(
                list({record.get("bank_id") or paper_bank_id for record in selected_records})
            )
        except Exception:
            gen_cls_map = {}
        result["questions"] = [
            {
                "number": i + 1,
                "source_question": n,
                "question_id": record["question_id"],
                "topic": record.get("topic"),
                "marks": record.get("marks"),
                "bloom_level": (gen_cls_map.get((record.get("bank_id") or paper_bank_id, record["question_id"])) or {}).get("bloom_level"),
                "bloom_confidence": (gen_cls_map.get((record.get("bank_id") or paper_bank_id, record["question_id"])) or {}).get("bloom_confidence"),
                "text": q,
                "formatted": parse_question(q),
            }
            for i, (n, q, record) in enumerate(
                zip(selected_source_numbers, selected_questions, selected_records)
            )
        ]
    else:
        result["questions"] = []

    paper_doc_hash = hashlib.sha256(
        json.dumps(
            {
                "paper_id": paper_id,
                "exam_name": request.exam_name,
                "bank_id": paper_bank_id,
                "question_ids": selected_question_ids,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    blockchain_gen = blockchain_service.record_paper_generated(
        paper_id=paper_id,
        document_hash=paper_doc_hash,
        generator_id=current_user.get("username") or str(current_user.get("sub")),
        metadata={
            "exam_name": request.exam_name,
            "question_count": len(selected_question_ids),
            "center_id": current_user.get("center_id"),
        },
    )
    result["blockchain"] = blockchain_gen

    audit.record({
        "event": "PAPER_GENERATED",
        "actor": current_user.get("username"),
        "center_id": current_user.get("center_id"),
        "paper_id": paper_id,
        "bank_id": paper_bank_id,
        "question_ids": selected_question_ids,
        "source_numbers": selected_source_numbers,
        "question_count": len(selected_question_ids),
        "exam_name": request.exam_name,
        "blueprint": blueprint,
        "document_hash": paper_doc_hash,
        "fabric_tx_id": blockchain_gen.get("tx_id"),
    })
    return result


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
            f"question-papers/{paper_id}/encrypted_question_paper.bin"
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

        blockchain_enc = blockchain_service.record_paper_encrypted(
            paper_id=paper_id,
            encrypted_package_hash=secure_metadata["sha256_hash"],
            encryption_algorithm=secure_metadata["encryption_algorithm"],
            metadata={
                "storage_reference": storage_ref,
                "pdf_sha256_hash": secure_metadata["pdf_sha256_hash"],
                "actor": current_user.get("username"),
            },
        )

        audit_result = audit.record(
            {
                "event": "PAPER_SECURED",
                "actor": current_user.get("username"),
                "paper_id": paper_id,
                "sha256_hash": secure_metadata["sha256_hash"],
                "storage_reference": storage_ref,
                "release_at": secure_metadata["release_at"],
                "fabric_tx_id": blockchain_enc.get("tx_id"),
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
            "blockchain": blockchain_enc,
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
        actual_hash = hashlib.sha256(encrypted_bytes).hexdigest()
        blockchain_service.verify_paper_integrity(
            paper_id,
            actual_hash,
            record["metadata"].get("sha256_hash"),
            role="CENTER_OFFICER",
        )
        pdf_bytes = security.decrypt_pdf(encrypted_bytes, record["metadata"])
        blockchain_service.record_paper_downloaded(
            paper_id,
            "shared-link",
            actual_hash,
            {"release_at": release_at.isoformat() if release_at else None},
        )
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
    except BlockchainVerificationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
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

    blockchain_release = blockchain_service.record_paper_released(
        paper_id=data.paper_id,
        scheduled_release_time=data.release_at.isoformat(),
        actual_release_time=datetime.now(timezone.utc).isoformat(),
        metadata={
            "center_ids": requested_center_ids,
            "assigned_by": current_user.get("username"),
        },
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
        "blockchain": blockchain_release,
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


@app.get("/api/controller/users")
def list_managed_users(current_user=Depends(require_master_admin)):
    """List users inside the caller's authorized center tree (no secrets/embeddings)."""
    ensure_center_schema()
    with connect_database() as conn:
        allowed_center_ids = sorted(managed_center_ids(conn, current_user))
        if current_user.get("role") == "CONTROLLER":
            rows = conn.execute(
                """SELECT u.id, u.username, u.role, u.center_id, ec.name, ec.code,
                          u.is_active, (u.face_embedding IS NOT NULL) AS face_enrolled
                   FROM users u
                   LEFT JOIN exam_centers ec ON ec.id = u.center_id
                   ORDER BY u.role, u.username"""
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT u.id, u.username, u.role, u.center_id, ec.name, ec.code,
                          u.is_active, (u.face_embedding IS NOT NULL) AS face_enrolled
                   FROM users u
                   LEFT JOIN exam_centers ec ON ec.id = u.center_id
                   WHERE u.center_id = ANY(%s)
                   ORDER BY u.role, u.username""",
                (allowed_center_ids,),
            ).fetchall()
    return {
        "users": [
            {
                "id": r[0],
                "username": r[1],
                "role": r[2],
                "center_id": r[3],
                "center_name": r[4],
                "center_code": r[5],
                "is_active": bool(r[6]),
                "face_enrolled": bool(r[7]),
            }
            for r in rows
        ]
    }


@app.patch("/api/controller/users/{user_id}/status")
def update_user_status(
    user_id: int,
    payload: UserStatusUpdateRequest,
    current_user=Depends(require_master_admin),
):
    """Enable or disable a user account inside the caller's authorized center tree."""
    if str(current_user.get("sub")) == str(user_id) and not payload.is_active:
        raise HTTPException(status_code=400, detail="You cannot deactivate your own active account.")
    ensure_center_schema()
    with connect_database() as conn:
        target = conn.execute(
            "SELECT id, username, role, center_id FROM users WHERE id = %s", (user_id,)
        ).fetchone()
        if not target:
            raise HTTPException(status_code=404, detail="User not found.")
        if current_user.get("role") != "CONTROLLER":
            allowed_center_ids = managed_center_ids(conn, current_user)
            if target[3] not in allowed_center_ids or target[2] == "CONTROLLER":
                raise HTTPException(status_code=403, detail="You cannot modify accounts outside your center tree.")
        conn.execute("UPDATE users SET is_active = %s WHERE id = %s", (bool(payload.is_active), user_id))
        conn.commit()
    audit.record_local({
        "event": "USER_STATUS_UPDATED",
        "actor": current_user.get("username"),
        "target_user_id": user_id,
        "target_username": target[1],
        "center_id": target[3],
        "is_active": bool(payload.is_active),
    })
    return {"id": user_id, "username": target[1], "is_active": bool(payload.is_active)}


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


def _sync_released_assignments(conn) -> None:
    """Promote scheduled assignments to RELEASED once their release time arrives."""
    conn.execute(
        """
        UPDATE paper_assignments
        SET status = 'RELEASED'
        WHERE status = 'SCHEDULED'
          AND release_at <= NOW()
        """
    )


@app.get("/api/controller/paper-assignments")
def get_all_paper_assignments(
    current_user=Depends(require_master_admin),
):
    ensure_center_schema()
    with connect_database() as conn:
        _sync_released_assignments(conn)
        conn.commit()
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
        actual_hash = hashlib.sha256(encrypted_bytes).hexdigest()

        result = security.verify_package(
            encrypted_bytes,
            record["metadata"]
        )
        if blockchain_service.enabled:
            try:
                bc_verify = blockchain_service.verify_paper_integrity(
                    paper_id,
                    actual_hash,
                    record["metadata"].get("sha256_hash"),
                    role="AUDITOR",
                )
                result["blockchain_verification"] = bc_verify
            except BlockchainVerificationError as exc:
                result["valid"] = False
                result["reason"] = str(exc)
                result["blockchain_verification"] = {
                    "verified": False,
                    "verification_status": "FAIL",
                    "actual_hash": actual_hash,
                    "expected_hash": record["metadata"].get("sha256_hash"),
                    "error": str(exc),
                }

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
        actual_hash = hashlib.sha256(encrypted_bytes).hexdigest()
        blockchain_service.verify_paper_integrity(
            paper_id,
            actual_hash,
            record["metadata"].get("sha256_hash"),
            role="AUDITOR",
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

    except BlockchainVerificationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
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
        _sync_released_assignments(conn)
        conn.commit()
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
    actual_hash = hashlib.sha256(encrypted_bytes).hexdigest()
    try:
        blockchain_service.verify_paper_integrity(
            paper_id,
            actual_hash,
            record["metadata"].get("sha256_hash"),
            role="CENTER_OFFICER",
        )
    except BlockchainVerificationError as exc:
        record_local_security_event({
            "event": "PAPER_INTEGRITY_FAILED",
            "actor": current_user.get("username"),
            "center_id": center_id,
            "paper_id": paper_id,
            "actual_hash": actual_hash,
            "reason": str(exc),
        })
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    pdf_bytes = security.decrypt_pdf(
        encrypted_bytes,
        record["metadata"]
    )
    blockchain_service.record_paper_downloaded(
        paper_id,
        str(center_id),
        actual_hash,
        {"actor": current_user.get("username")},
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
        _sync_released_assignments(conn)
        conn.commit()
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
@app.post("/api/face/detect")
async def detect_face_probe(
    request: Request,
    file: UploadFile = File(...),
    current_user=Depends(get_face_auth_context),
):
    """Lightweight live positioning probe. Never stores frames or approves login."""
    if current_user.get("role") not in {"CONTROLLER", "MASTER_CENTER", "CENTER_OFFICER"}:
        raise HTTPException(status_code=403, detail="Face detection is not allowed for this role.")
    if current_user.get("token_use") == "preauth" and not pending_face_session(current_user):
        raise HTTPException(status_code=401, detail="Authentication session expired. Please sign in again.")
    try:
        image_bytes = await file.read()
        if not image_bytes:
            raise ValueError("Empty camera frame received")
        if len(image_bytes) > 5 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="Camera frame exceeds the allowed size.")
        return await run_in_threadpool(detect_faces_with_meta, image_bytes)
    except HTTPException:
        raise
    except ImportError:
        raise HTTPException(status_code=503, detail="Face detection model is unavailable on the server.")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception:
        raise HTTPException(status_code=503, detail="Face detection service encountered an error.")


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
        session_expired = False
        if current_user.get("token_use") == "preauth":
            record_preauth_failure(current_user, request, "LIVENESS_REJECTED")
            session = pending_face_session(current_user)
            if session:
                retries = int(session.get("liveness_attempts", 0)) + 1
                session["liveness_attempts"] = retries
                if retries >= 3:
                    pending_face_sessions.pop(current_user.get("jti"), None)
                    session_expired = True
            else:
                session_expired = True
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
                "session_expired": session_expired,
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


# ============================================================
# HYPERLEDGER FABRIC BLOCKCHAIN AUDIT & VERIFICATION APIs
# ============================================================


@app.get("/api/blockchain/status")
def get_blockchain_status(current_user=Depends(require_master_admin)):
    ensure_center_schema()
    health = blockchain_service.get_gateway_health()
    outbox = blockchain_service.list_outbox_events(limit=20)
    latest_tx = next((item for item in outbox if item.get("status") == "COMMITTED" and item.get("fabric_tx_id")), None)
    return {
        "enabled": blockchain_service.enabled,
        "health": health,
        "channel": settings.fabric_channel_name,
        "chaincode": settings.fabric_chaincode_name,
        "latest_transaction": latest_tx,
        "outbox_summary": {
            "recent_count": len(outbox),
            "pending_count": sum(1 for item in outbox if item.get("status") in ("PENDING", "SUBMITTED")),
            "failed_count": sum(1 for item in outbox if item.get("status") == "FAILED"),
        },
    }


@app.get("/api/blockchain/outbox")
def get_blockchain_outbox(
    paper_id: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    current_user=Depends(require_master_admin),
):
    ensure_center_schema()
    return {"events": blockchain_service.list_outbox_events(paper_id=paper_id, limit=limit)}


@app.post("/api/blockchain/outbox/flush")
def flush_blockchain_outbox(current_user=Depends(require_master_admin)):
    ensure_center_schema()
    return blockchain_service.flush_pending_outbox()


@app.get("/api/blockchain/papers/{paper_id}/history")
def get_blockchain_paper_history(paper_id: str, current_user=Depends(require_master_admin)):
    ensure_center_schema()
    record = metadata_store.get(paper_id)
    if record:
        ensure_master_resource_access(record, current_user)
    try:
        ledger = blockchain_service.get_paper_audit_history(paper_id)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Could not query Fabric paper history: {exc}") from exc
    return {
        "paper_id": paper_id,
        "events": ledger.get("events", []),
        "outbox": blockchain_service.list_outbox_events(paper_id=paper_id, limit=100),
    }


@app.get("/api/blockchain/papers/{paper_id}/latest")
def get_blockchain_latest_paper_record(paper_id: str, current_user=Depends(require_master_admin)):
    ensure_center_schema()
    record = metadata_store.get(paper_id)
    if record:
        ensure_master_resource_access(record, current_user)
    try:
        return blockchain_service.get_latest_paper_record(paper_id)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Could not query latest Fabric paper record: {exc}") from exc


@app.get("/api/blockchain/papers/{paper_id}/transactions")
def get_blockchain_paper_transactions(paper_id: str, current_user=Depends(require_master_admin)):
    ensure_center_schema()
    record = metadata_store.get(paper_id)
    if record:
        ensure_master_resource_access(record, current_user)
    try:
        return blockchain_service.get_transaction_history(paper_id)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Could not query Fabric transaction history: {exc}") from exc


@app.post("/api/blockchain/papers/{paper_id}/verify")
def verify_paper_against_blockchain(paper_id: str, current_user=Depends(require_master_admin)):
    ensure_center_schema()
    record = metadata_store.get(paper_id)
    if not record:
        raise HTTPException(status_code=404, detail="Secure paper metadata not found.")
    ensure_master_resource_access(record, current_user)
    encrypted_bytes = object_storage.get(record["storage_path"])
    actual_hash = hashlib.sha256(encrypted_bytes).hexdigest()
    expected_hash = (record.get("metadata") or {}).get("sha256_hash")
    try:
        result = blockchain_service.verify_paper_integrity(
            paper_id,
            actual_hash,
            expected_hash,
            role="AUDITOR",
        )
        return result
    except BlockchainVerificationError as exc:
        return {
            "verified": False,
            "verification_status": "FAIL",
            "expected_hash": expected_hash,
            "actual_hash": actual_hash,
            "error": str(exc),
        }
