"""Platform-request endpoints (/api/requests).

Any signed-in user can submit a request for a platform they want natively
supported (POST), read the full feed newest first (GET - read-only
transparency: there is no per-user scoping, everyone sees what others have
asked for, with the submitter's username), and delete their own rows
(DELETE - the per-row action on /dashboard/requests; superusers delete any
row from the Admin Panel's cleanup). Each request also carries a PRIVATE
comment thread (GET/POST /{id}/comments) between the submitter and the
superusers - never rendered on the shared feed. Rows are user-owned:
purge_user_data in main.py removes them (and their comments) with the
account.
"""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from auth import decode_access_token
from database import User, UserRole, get_db
from models.mcp_models import UserPlatformRequest, UserRequestComment
from utils.logging_setup import logger

router = APIRouter(prefix="/api/requests", tags=["platform-requests"])


# ---------------------------------------------------------------------------
# Auth dependencies (self-contained to avoid circular import with main.py,
# the same way api/mcp_endpoints.py defines its own get_current_user)
# ---------------------------------------------------------------------------
def get_current_user(request: Request, db: Session = Depends(get_db)) -> User:
    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing or invalid authentication token")
    token = auth_header.split(" ", 1)[1]
    payload = decode_access_token(token)
    if not payload:
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    username = payload.get("sub")
    user = db.query(User).filter(User.username == username).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return user


def get_superuser(current_user: User = Depends(get_current_user)) -> User:
    if current_user.role != UserRole.SUPERUSER:
        raise HTTPException(status_code=403, detail="Operation restricted to superusers only")
    return current_user


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------
class PlatformRequestIn(BaseModel):
    platform_name: str = Field(..., max_length=80, description="The platform to request.")
    description: str | None = Field(None, max_length=2000, description="Optional: what it is for.")


class PlatformRequestCreated(BaseModel):
    id: int
    platform_name: str
    description: str | None
    created_at: datetime


class PlatformRequestOut(BaseModel):
    id: int
    platform_name: str
    description: str | None
    created_at: datetime
    username: str  # the submitter's username (join to users)


class RequestCommentIn(BaseModel):
    body: str = Field(..., max_length=2000, description="The comment text (2000 chars, the request-description cap).")


class RequestCommentOut(BaseModel):
    id: int
    body: str
    username: str  # the commenter's username (join to users)
    created_at: datetime


# ---------------------------------------------------------------------------
# Routes (sync def: only sync DB work, so FastAPI runs them in the threadpool)
# ---------------------------------------------------------------------------
@router.get("", response_model=list[PlatformRequestOut])
def list_platform_requests(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Every platform request, newest first, with the submitter's username."""
    rows = (
        db.query(UserPlatformRequest, User.username)
        .join(User, User.id == UserPlatformRequest.user_id)
        .order_by(UserPlatformRequest.created_at.desc(), UserPlatformRequest.id.desc())
        .all()
    )
    return [
        PlatformRequestOut(
            id=row.id,
            platform_name=row.platform_name,
            description=row.description,
            created_at=row.created_at,
            username=username,
        )
        for row, username in rows
    ]


@router.post("", response_model=PlatformRequestCreated, status_code=201)
def create_platform_request(
    body: PlatformRequestIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Submit a request for a platform the user wants natively supported."""
    name = body.platform_name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Platform name is required")
    row = UserPlatformRequest(
        user_id=current_user.id,
        platform_name=name,
        description=(body.description or "").strip() or None,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    logger.info(f"User {current_user.username} requested platform {row.platform_name} (id={row.id})")
    return row


@router.delete("/{request_id}")
def delete_platform_request(
    request_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Delete a request row (the submitter or a superuser).

    Ordering (matching the destructive routes in this router): the
    superuser check first, then ownership, then the 404 - so a third party
    never learns whether an unknown id exists (403 either way) while a
    superuser still gets the clean 404.
    """
    row = db.query(UserPlatformRequest).filter(UserPlatformRequest.id == request_id).first()
    is_superuser = current_user.role == UserRole.SUPERUSER
    is_owner = row is not None and row.user_id == current_user.id
    if not (is_superuser or is_owner):
        raise HTTPException(status_code=403, detail="You can only delete your own requests")
    if not row:
        raise HTTPException(status_code=404, detail="Not found")
    # Explicit comment teardown (not the declared request_id CASCADE): the
    # same every-engine rule as the config delete's usage-row bulk update -
    # SQLite test DBs do not enforce FKs, and the thread must die with its
    # request everywhere.
    db.query(UserRequestComment).filter(UserRequestComment.request_id == row.id).delete(synchronize_session=False)
    db.delete(row)
    db.commit()
    logger.info(f"User {current_user.username} deleted platform request id={request_id}")
    return {"status": "deleted", "id": request_id}


def _request_row_or_privilege_error(
    request_id: int, db: Session, current_user: User, action: str
) -> UserPlatformRequest:
    """Shared privilege gate for the comment thread routes: the superuser
    check first, then ownership, then the 404 (the delete ordering) - a
    third party is 403 on both known and unknown request ids, so an
    unknown id never 404s to a caller without privilege over it.
    """
    row = db.query(UserPlatformRequest).filter(UserPlatformRequest.id == request_id).first()
    is_superuser = current_user.role == UserRole.SUPERUSER
    is_owner = row is not None and row.user_id == current_user.id
    if not (is_superuser or is_owner):
        raise HTTPException(status_code=403, detail=f"You can only {action} your own requests")
    if not row:
        raise HTTPException(status_code=404, detail="Not found")
    return row


@router.post("/{request_id}/comments", response_model=RequestCommentOut, status_code=201)
def add_request_comment(
    request_id: int,
    body: RequestCommentIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Post a comment on a request's private thread (submitter or superuser).

    Blank body is a 400 and an over-long one a 422 - the same shapes as the
    submit endpoint (strip-then-check, Pydantic max_length).
    """
    row = _request_row_or_privilege_error(request_id, db, current_user, "comment on")
    text = (body.body or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="Comment body is required")
    comment = UserRequestComment(request_id=row.id, user_id=current_user.id, body=text)
    db.add(comment)
    db.commit()
    db.refresh(comment)
    logger.info(f"User {current_user.username} commented on platform request id={row.id}")
    return RequestCommentOut(
        id=comment.id, body=comment.body, username=current_user.username, created_at=comment.created_at
    )


@router.get("/{request_id}/comments", response_model=list[RequestCommentOut])
def list_request_comments(
    request_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """The request's private comment thread, oldest first (submitter or
    superuser only). Each comment carries the commenter's username +
    created_at. Deliberately NOT part of the shared feed."""
    row = _request_row_or_privilege_error(request_id, db, current_user, "read comments on")
    comments = (
        db.query(UserRequestComment, User.username)
        .join(User, User.id == UserRequestComment.user_id)
        .filter(UserRequestComment.request_id == row.id)
        .order_by(UserRequestComment.created_at.asc(), UserRequestComment.id.asc())
        .all()
    )
    return [
        RequestCommentOut(id=c.id, body=c.body, username=username, created_at=c.created_at)
        for c, username in comments
    ]
