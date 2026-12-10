"""FastAPI app: health, login, document list, ask, upload, and admin reindex.

The caller's group always comes from the verified JWT. Request bodies cannot set it.
"""

from __future__ import annotations

import logging
import re
import tempfile
import time
import uuid
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from typing import Any, Literal

from fastapi import Depends, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from app.auth import (AuthError, User, authenticate, create_token, decode_token,
                      hash_password, load_users)
from app.config import ROOT, ConfigError, Settings, load_settings
from app.dataset import get_dataset, sync_dataset
from app.ingest.indexer import _load_manifest, _save_manifest, build_doc_chunks
from app.ingest.sources import SourceDoc
from app.pipeline import RagPipeline, build_pipeline, manifest_path

log = logging.getLogger("insurance_rag")

# Uploaded PDFs land here (persists across restarts, excluded from git)
UPLOAD_DIR = ROOT / "data" / "uploads"
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
UPLOAD_STREAM_CHUNK = 1024 * 1024
PDF_MAGIC = b"%PDF-"
DEFAULT_RATE_LIMITS = {
    "login": (30, 60),
    "ask": (30, 60),
    "upload": (5, 60),
}


class HealthResponse(BaseModel):
    status: str
    app: str
    version: str
    stage: str | None
    mode: str
    readonly: bool
    admin_requires_password: bool = False
    disclaimer: str


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    username: str
    group: str
    display_name: str


class AskRequest(BaseModel):
    question: str = Field(min_length=3, max_length=1000)
    version_scope: Literal["latest", "all"] = "latest"


class CitationOut(BaseModel):
    doc_id: str
    page: int
    verified: bool


class SourceOut(BaseModel):
    doc_id: str
    title: str
    version: str
    page: int
    section: str
    score: float
    text: str


class AskResponse(BaseModel):
    answer: str
    refused: bool
    refusal_reason: str
    citations: list[CitationOut]
    sources: list[SourceOut]
    timings_ms: dict[str, float]
    disclaimer: str


class UploadResponse(BaseModel):
    doc_id: str
    filename: str
    chunks_indexed: int
    verified: bool
    allowed_groups: list[str]
    message: str


class DeleteDocResponse(BaseModel):
    doc_id: str
    chunks_deleted: int
    message: str


class SlidingWindowLimiter:
    """Thread-safe in-memory per-key sliding-window rate limiter."""

    def __init__(self, limits: dict[str, tuple[int, int]]) -> None:
        self._limits = limits
        self._hits: dict[tuple[str, str], deque[float]] = defaultdict(deque)
        self._lock = Lock()

    def check(self, bucket: str, key: str) -> None:
        max_req, window = self._limits.get(bucket, (0, 60))
        if max_req <= 0:
            return
        now = time.monotonic()
        cutoff = now - window
        with self._lock:
            q = self._hits[(bucket, key)]
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= max_req:
                raise HTTPException(429, f"Rate limit exceeded for {bucket}; try again shortly")
            q.append(now)


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


@dataclass
class Runtime:
    settings: Settings
    offline: bool
    dataset: str
    pipeline: RagPipeline | None = None
    users: dict[str, Any] = field(default_factory=dict)
    manifest: Path | None = None

    def get_pipeline(self) -> RagPipeline:
        """Built on first use so /health stays fast and model downloads happen once."""
        if self.pipeline is None:
            self.pipeline = build_pipeline(self.settings, offline=self.offline)
            if self.offline:  # in-memory store starts empty, so index the bundled demo data
                self.manifest = Path(tempfile.mkdtemp()) / "manifest.json"
                sync_dataset(self.pipeline, self.settings,
                             get_dataset(self.settings, self.dataset), True, self.manifest)
        return self.pipeline


def _env_int(name: str, default: int) -> int:
    import os
    raw = os.environ.get(name, "").strip()
    return int(raw) if raw.isdigit() else default


def create_app(settings: Settings | None = None, offline: bool | None = None,
               pipeline_factory: Callable[[], RagPipeline] | None = None,
               public_demo_readonly: bool | None = None,
               admin_password: str | None = None,
               rate_limits: dict[str, tuple[int, int]] | None = None) -> FastAPI:
    import os

    settings = settings or load_settings()
    if offline is None:
        offline = os.environ.get("RAG_OFFLINE", "") == "1"
    if public_demo_readonly is None:
        public_demo_readonly = os.environ.get("PUBLIC_DEMO_READONLY", "") == "1"
    admin_pw = admin_password if admin_password is not None else os.environ.get("ADMIN_PASSWORD", "").strip()

    runtime = Runtime(settings, offline, "synthetic" if offline else "real")
    if pipeline_factory is not None:
        runtime.pipeline = pipeline_factory()
    runtime.users = load_users(ROOT / settings.get("auth.users_file"))
    if admin_pw and "carol" in runtime.users:
        runtime.users["carol"] = {**runtime.users["carol"], "password_hash": hash_password(admin_pw)}

    limits = rate_limits or {
        "login": (_env_int("RATE_LIMIT_LOGIN", DEFAULT_RATE_LIMITS["login"][0]), 60),
        "ask": (_env_int("RATE_LIMIT_ASK", DEFAULT_RATE_LIMITS["ask"][0]), 60),
        "upload": (_env_int("RATE_LIMIT_UPLOAD", DEFAULT_RATE_LIMITS["upload"][0]), 60),
    }
    limiter = SlidingWindowLimiter(limits)

    groups = settings.get("auth.groups")
    algorithm = settings.get("auth.algorithm")
    disclaimer = settings.get("app.disclaimer")

    app = FastAPI(title=settings.get("app.name"), version=settings.get("app.version"),
                  description=f"RAG over health insurance policies. {disclaimer}")
    app.add_middleware(CORSMiddleware, allow_origins=settings.get("server.cors_origins", []),
                       allow_methods=["GET", "POST", "DELETE"],
                       allow_headers=["Authorization", "Content-Type"])
    bearer = HTTPBearer(auto_error=False)

    def current_user(creds: HTTPAuthorizationCredentials | None = Depends(bearer)) -> User:
        if creds is None:
            raise HTTPException(401, "Missing bearer token")
        try:
            return decode_token(creds.credentials, settings.require_auth_secret(), algorithm,
                                groups)
        except AuthError as exc:
            raise HTTPException(401, str(exc)) from exc
        except ConfigError as exc:
            log.error("auth misconfigured: %s", exc)
            raise HTTPException(500, "Server authentication is not configured") from exc

    @app.get("/health", response_model=HealthResponse, tags=["system"])
    def health() -> HealthResponse:
        return HealthResponse(status="ok", app=settings.get("app.name"),
                              version=settings.get("app.version"), stage=settings.stage,
                              mode="offline-demo" if offline else "live",
                              readonly=public_demo_readonly,
                              admin_requires_password=bool(admin_pw),
                              disclaimer=disclaimer)

    @app.post("/auth/login", response_model=TokenResponse, tags=["auth"])
    def login(body: LoginRequest, request: Request) -> TokenResponse:
        limiter.check("login", _client_ip(request))
        if public_demo_readonly and body.username == "carol" and not admin_pw:
            raise HTTPException(403, "Admin login is disabled in read-only public demo mode")
        try:
            user = authenticate(runtime.users, body.username, body.password)
            token = create_token(user, settings.require_auth_secret(), algorithm,
                                 int(settings.get("auth.access_token_expire_minutes")))
        except AuthError as exc:
            raise HTTPException(401, str(exc)) from exc
        except ConfigError as exc:
            log.error("auth misconfigured: %s", exc)
            raise HTTPException(500, "Server authentication is not configured") from exc
        return TokenResponse(access_token=token, username=user.username, group=user.group,
                             display_name=user.display_name)

    @app.get("/documents", tags=["rag"])
    def documents(user: User = Depends(current_user)) -> list[dict]:
        docs = runtime.get_pipeline().store.list_docs([user.group])
        return [{**d, "verified": not d["doc_id"].startswith("UPLOAD_")} for d in docs]

    @app.post("/ask", response_model=AskResponse, tags=["rag"])
    def ask(body: AskRequest, request: Request, user: User = Depends(current_user)) -> AskResponse:
        limiter.check("ask", f"{user.username}:{_client_ip(request)}")
        result = runtime.get_pipeline().ask(body.question, user.group, body.version_scope)
        sources = [SourceOut(doc_id=h.chunk.doc_id, title=h.chunk.title, version=h.chunk.version,
                             page=h.chunk.page, section=h.chunk.section, score=h.score,
                             text=h.chunk.text) for h in result.context_hits]
        return AskResponse(
            answer=result.answer, refused=result.refused, refusal_reason=result.refusal_reason,
            citations=[CitationOut(doc_id=c.doc_id, page=c.page, verified=c.verified)
                       for c in result.citations],
            sources=sources, timings_ms=result.timings_ms, disclaimer=disclaimer)

    @app.post("/upload", response_model=UploadResponse, tags=["rag"])
    async def upload_pdf(request: Request, file: UploadFile = File(...),
                         user: User = Depends(current_user)) -> UploadResponse:
        """Upload a PDF (agent/admin only, scoped to uploader's group, marked unverified)."""
        if public_demo_readonly:
            raise HTTPException(403, "Uploads are disabled in read-only public demo mode")
        if user.group not in ("agent", "admin"):
            raise HTTPException(403, "Only agents and admins can upload documents")
        limiter.check("upload", f"{user.username}:{_client_ip(request)}")

        if not file.filename or not file.filename.lower().endswith(".pdf"):
            raise HTTPException(400, "Only PDF files are accepted")

        safe_name = re.sub(r"[^\w.\-]", "_", file.filename or "upload.pdf")
        doc_id = f"UPLOAD_{uuid.uuid4().hex[:8].upper()}_{safe_name[:-4]}"[:64]
        dest = UPLOAD_DIR / f"{doc_id}.pdf"
        UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

        # Stream in 1 MB chunks: enforce PDF magic header and size cap before buffering in memory
        total_bytes = 0
        try:
            with dest.open("wb") as out:
                while True:
                    chunk = await file.read(UPLOAD_STREAM_CHUNK)
                    if not chunk:
                        break
                    if total_bytes == 0 and not chunk.startswith(PDF_MAGIC):
                        raise HTTPException(400, "Invalid PDF file (missing %PDF- header)")
                    total_bytes += len(chunk)
                    if total_bytes > MAX_UPLOAD_BYTES:
                        raise HTTPException(413, "File too large (max 50 MB)")
                    out.write(chunk)
            if total_bytes == 0:
                raise HTTPException(400, "Uploaded PDF file is empty")
        except HTTPException:
            dest.unlink(missing_ok=True)
            raise
        except Exception as exc:
            dest.unlink(missing_ok=True)
            raise HTTPException(500, f"Failed to save upload: {exc}") from exc
        finally:
            await file.close()

        log.info("upload: saved %s (%d bytes) as %s for group=%s",
                 file.filename, total_bytes, dest, user.group)

        pipeline = runtime.get_pipeline()
        cfg = settings.cfg
        # Scope strictly to the uploader's own group so customer searches never see unverified uploads
        allowed_groups = (user.group,)
        source = SourceDoc(
            doc_id=doc_id,
            kind="upload_unverified",
            insurer="",
            product=f"[UNVERIFIED] {safe_name[:-4]}",
            version="v1",
            path=dest,
            allowed_groups=allowed_groups,
            is_latest=True,
        )
        try:
            chunks = build_doc_chunks(source, cfg)
        except Exception as exc:
            dest.unlink(missing_ok=True)
            log.error("upload: chunking failed for %s: %s", doc_id, exc)
            raise HTTPException(400, f"Could not parse PDF: {exc}") from exc

        if not chunks:
            dest.unlink(missing_ok=True)
            raise HTTPException(422, "PDF produced no text — it may be image-only. "
                                "Try scanning with OCR enabled.")

        batch = int(cfg.get("ingest", {}).get("batch_size", 32))
        for i in range(0, len(chunks), batch):
            part = chunks[i:i + batch]
            pipeline.store.upsert(part,
                                  pipeline.embedder.embed_documents([c.text for c in part]))
        log.info("upload: indexed %d unverified chunks for %s (groups=%s)",
                 len(chunks), doc_id, allowed_groups)
        return UploadResponse(
            doc_id=doc_id,
            filename=file.filename or safe_name,
            chunks_indexed=len(chunks),
            verified=False,
            allowed_groups=list(allowed_groups),
            message=(
                f"Indexed {len(chunks)} chunks as UNVERIFIED (visible only to '{user.group}')."
            ),
        )

    @app.post("/admin/reindex", tags=["admin"])
    def reindex(user: User = Depends(current_user)) -> dict:
        if public_demo_readonly:
            raise HTTPException(403, "Admin mutations are disabled in read-only public demo mode")
        if user.group != "admin":
            raise HTTPException(403, "Admin only")
        pipeline = runtime.get_pipeline()
        report = sync_dataset(pipeline, settings, get_dataset(settings, runtime.dataset),
                              runtime.offline, runtime.manifest)
        return report.as_dict()

    @app.delete("/admin/documents/{doc_id}", response_model=DeleteDocResponse, tags=["admin"])
    def delete_document(doc_id: str, user: User = Depends(current_user)) -> DeleteDocResponse:
        """Remove a document and its chunks from the vector store (admin only)."""
        if public_demo_readonly:
            raise HTTPException(403, "Admin mutations are disabled in read-only public demo mode")
        if user.group != "admin":
            raise HTTPException(403, "Admin only")
        if ".." in doc_id or not re.fullmatch(r"[A-Za-z0-9_.\-]+", doc_id):
            raise HTTPException(400, "Invalid document ID")
        pipeline = runtime.get_pipeline()
        deleted = pipeline.store.delete_doc(doc_id)
        if deleted == 0:
            raise HTTPException(404, f"Document '{doc_id}' not found")
        if doc_id.startswith("UPLOAD_"):
            (UPLOAD_DIR / f"{doc_id}.pdf").unlink(missing_ok=True)
        mpath = runtime.manifest or manifest_path(settings, runtime.offline)
        if mpath.exists():
            manifest = _load_manifest(mpath)
            if doc_id in manifest:
                del manifest[doc_id]
                _save_manifest(mpath, manifest)
        log.info("admin: deleted %s (%d chunks)", doc_id, deleted)
        return DeleteDocResponse(
            doc_id=doc_id,
            chunks_deleted=deleted,
            message=f"Deleted '{doc_id}' ({deleted} chunks).",
        )

    return app


app = create_app()
