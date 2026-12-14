from contextlib import asynccontextmanager
import logging
import re
from pathlib import Path
from pathlib import PurePosixPath, PureWindowsPath
from uuid import uuid4

from fastapi import (
    BackgroundTasks,
    Depends,
    FastAPI,
    File,
    HTTPException,
    Request,
    UploadFile,
    status,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .config import settings
from .database import get_db, init_db
from .models import Document, DocumentChunk, DocumentStatus, Role, Tenant, User
from .processing import chunk_text, extract_text
from .retrieval import grounded_answer, retrieve_chunks
from .schemas import (
    AnswerResponse,
    Citation,
    DocumentResponse,
    LoginRequest,
    QuestionRequest,
    TenantRegistration,
    TokenResponse,
)
from .security import create_access_token, get_current_user, hash_password, require_admin, verify_password

logger = logging.getLogger("knowly")


def safe_filename(filename: str) -> str:
    name = PureWindowsPath(filename).name or PurePosixPath(filename).name
    name = re.sub(r"[^A-Za-z0-9._-]", "_", name).strip(".")
    return (name or "upload")[:255]


@asynccontextmanager
async def lifespan(_application: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="Knowly API",
    version="1.0.0",
    docs_url="/docs" if settings.app_env != "production" else None,
    redoc_url=None,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    forwarded_proto = request.headers.get("x-forwarded-proto", "").lower()
    if settings.app_env == "production" and (request.url.scheme == "https" or forwarded_proto == "https"):
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    del request
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, _exc: Exception):
    logger.exception("Unhandled request error", extra={"path": request.url.path})
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": "Something went wrong. Please try again."},
    )


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "knowly-api"}


@app.get("/ready")
def ready(db: Session = Depends(get_db)) -> dict[str, str]:
    try:
        db.execute(text("SELECT 1"))
        return {"status": "ready", "service": "knowly-api"}
    except Exception as exc:
        logger.exception("Database readiness check failed")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The service is temporarily unavailable.",
        ) from exc


@app.post("/auth/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
def register(payload: TenantRegistration, db: Session = Depends(get_db)):
    try:
        tenant = Tenant(name=payload.tenant_name)
        db.add(tenant)
        db.flush()
        user = User(
            tenant_id=tenant.id,
            email=str(payload.email).lower(),
            password_hash=hash_password(payload.password),
            role=Role.admin,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists in this workspace.",
        ) from exc
    return TokenResponse(
        access_token=create_access_token(user),
        tenant_id=tenant.id,
        role=user.role,
    )


@app.post("/auth/login", response_model=TokenResponse)
def login(payload: LoginRequest, db: Session = Depends(get_db)):
    user = db.scalar(
        select(User).where(
            User.tenant_id == payload.tenant_id,
            User.email == str(payload.email).lower(),
        )
    )
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="The email, workspace ID, or password is incorrect.",
        )
    return TokenResponse(
        access_token=create_access_token(user),
        tenant_id=user.tenant_id,
        role=user.role,
    )


def process_document(document_id: str) -> None:
    db = next(get_db())
    try:
        document = db.get(Document, document_id)
        if not document:
            return

        document.status = DocumentStatus.processing
        document.error = None
        db.commit()

        extracted = extract_text(
            Path(document.storage_path),
            document.content_type,
            document.filename,
        )
        chunks = chunk_text(extracted)
        if not chunks:
            raise ValueError("No readable text was found in this document")

        db.query(DocumentChunk).filter(
            DocumentChunk.document_id == document.id,
            DocumentChunk.tenant_id == document.tenant_id,
        ).delete(synchronize_session=False)
        for index, content in enumerate(chunks):
            db.add(
                DocumentChunk(
                    tenant_id=document.tenant_id,
                    document_id=document.id,
                    chunk_index=index,
                    content=content,
                )
            )
        document.chunk_count = len(chunks)
        document.status = DocumentStatus.indexed
        db.commit()
    except Exception as exc:
        db.rollback()
        document = db.get(Document, document_id)
        if document:
            document.status = DocumentStatus.failed
            document.error = str(exc)[:2000]
            db.commit()
    finally:
        db.close()


@app.post("/documents", response_model=DocumentResponse, status_code=status.HTTP_202_ACCEPTED)
async def upload_document(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not file.filename:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Choose a file before uploading.")
    allowed = {
        "application/pdf",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "text/csv",
        "text/plain",
    }
    content_type = file.content_type or "application/octet-stream"
    if content_type not in allowed:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="This file type isn't supported. Try a PDF, Word, CSV, or text file.",
        )

    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    data = await file.read(max_bytes + 1)
    if not data:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="This file is empty.")
    if len(data) > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"This file is too large. Choose a file smaller than {settings.max_upload_size_mb} MB.",
        )

    tenant_dir = settings.upload_dir / user.tenant_id
    tenant_dir.mkdir(parents=True, exist_ok=True)
    safe_name = safe_filename(file.filename)
    unique_name = f"{uuid4().hex}-{safe_name}"
    storage_path = tenant_dir / unique_name
    storage_path.write_bytes(data)

    document = Document(
        tenant_id=user.tenant_id,
        filename=safe_name,
        content_type=content_type,
        storage_path=str(storage_path),
        status=DocumentStatus.uploaded,
    )
    db.add(document)
    db.commit()
    db.refresh(document)
    background_tasks.add_task(process_document, document.id)
    return document


@app.get("/documents", response_model=list[DocumentResponse])
def list_documents(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return db.scalars(
        select(Document)
        .where(Document.tenant_id == user.tenant_id)
        .order_by(Document.created_at.desc())
    ).all()


@app.get("/documents/{document_id}", response_model=DocumentResponse)
def get_document(
    document_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    document = db.scalar(
        select(Document).where(Document.id == document_id, Document.tenant_id == user.tenant_id)
    )
    if not document:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="We couldn't find that document.")
    return document


@app.delete("/documents/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_document(
    document_id: str,
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    document = db.scalar(
        select(Document).where(Document.id == document_id, Document.tenant_id == user.tenant_id)
    )
    if not document:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="We couldn't find that document.")
    try:
        Path(document.storage_path).unlink(missing_ok=True)
    except OSError:
        pass
    db.delete(document)
    db.commit()


@app.post("/chat/query", response_model=AnswerResponse)
def query_knowledge(
    payload: QuestionRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    indexed_document_ids = db.scalars(
        select(Document.id).where(
            Document.tenant_id == user.tenant_id,
            Document.status == DocumentStatus.indexed,
        )
    ).all()
    if not indexed_document_ids:
        return AnswerResponse(
            answer="Add a document and wait until it's ready before asking a question.",
            citations=[],
        )

    chunks = db.scalars(
        select(DocumentChunk)
        .join(Document, Document.id == DocumentChunk.document_id)
        .where(
            DocumentChunk.tenant_id == user.tenant_id,
            DocumentChunk.document_id.in_(indexed_document_ids),
        )
    ).all()
    results = retrieve_chunks(list(chunks), payload.question, payload.top_k)
    answer = grounded_answer(payload.question, results)
    citations = [
        Citation(
            document_id=chunk.document_id,
            filename=chunk.document.filename,
            chunk_index=chunk.chunk_index,
            excerpt=chunk.content[:500],
        )
        for chunk, _ in results
    ]
    return AnswerResponse(answer=answer, citations=citations)
