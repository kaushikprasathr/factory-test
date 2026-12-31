"""Examples for rules.yml. Never imported or run. `ruleid` marks a line that must be flagged; `ok` one that must not."""
import uuid
from typing import Annotated, Optional

import httpx
from fastapi import APIRouter, Cookie, Depends, FastAPI, Header, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base, TenantMixin

router = APIRouter()
PAGES = {"help": "https://example.com/help"}


# ok: table-without-tenant
class Tenant(Base):
    __tablename__ = "tenants"
    id: Mapped[int] = mapped_column(primary_key=True)


# ok: table-without-tenant
class Good(Base):
    __tablename__ = "good"
    id: Mapped[int] = mapped_column(primary_key=True)
    # ok: tenant-optional
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)


# ruleid: table-without-tenant
class Forgotten(Base):
    __tablename__ = "forgotten"
    id: Mapped[int] = mapped_column(primary_key=True)


# ruleid: table-without-tenant
class Hidden(TenantMixin, Base):
    __tablename__ = "hidden"
    id: Mapped[int] = mapped_column(primary_key=True)


# ruleid: table-without-tenant
class NoReference(Base):
    __tablename__ = "no_reference"
    tenant_id: Mapped[int] = mapped_column()


class Loose(Base):
    __tablename__ = "loose"
    # ruleid: tenant-optional
    tenant_id: Mapped[int | None] = mapped_column(ForeignKey("tenants.id"))


class Loose2(Base):
    __tablename__ = "loose2"
    # ruleid: tenant-optional
    tenant_id: Mapped[Optional[int]] = mapped_column(ForeignKey("tenants.id"))


class Loose3(Base):
    __tablename__ = "loose3"
    # ruleid: tenant-optional
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), nullable=True)


# ruleid: tenant-from-caller
@router.get("/api/{tenant_id}/notes")
def notes_of(tenant_id: int): ...


# ruleid: tenant-from-caller
@router.post("/api/notes")
async def add_note(text: str, tenant_id: int): ...


# ruleid: tenant-from-caller
def from_header(x_tenant_id: str = Header()): ...


# ruleid: tenant-from-caller
def from_cookie(tenant: Annotated[str, Cookie()]): ...


def from_request(request: Request):
    # ruleid: tenant-from-caller
    return request.headers.get("X-Tenant-ID")


# ok: tenant-from-caller
@router.get("/api/notes")
def notes(tenant_id: Annotated[int, Depends(notes_of)]): ...


CallerTenant = Annotated[int, Depends(notes_of)]


# ok: tenant-from-caller
@router.get("/api/more-notes")
def more_notes(tenant_id: CallerTenant): ...


# ok: tenant-from-caller
@router.get("/api/old-style")
def old_style(tenant_id: int = Depends(notes_of)): ...


# ok: tenant-from-caller
def list_notes(session, tenant_id: int): ...


@router.get("/api/fetch")
def fetch(url: str):
    # ruleid: caller-value-in-dangerous-place
    return httpx.get(url).text


def load(address):
    # ruleid: caller-value-in-dangerous-place
    return httpx.get(address).text


@router.get("/api/fetch-in-helper")
async def fetch_in_helper(url: str):
    return load(url)


@router.get("/api/next")
def go(next: str = "/"):
    # ruleid: caller-value-in-dangerous-place
    return RedirectResponse(next)


@router.get("/api/file")
def file(name: str):
    # ruleid: caller-value-in-dangerous-place
    return FileResponse("files/" + name)


@router.get("/api/hello")
def hello(name: str):
    # ruleid: caller-value-in-dangerous-place
    return HTMLResponse(f"<h1>{name}</h1>")


@router.get("/api/page")
def page(name: str):
    # ok: caller-value-in-dangerous-place
    return RedirectResponse(PAGES[name])


@router.get("/api/partner")
def partner(settings: Annotated[object, Depends(notes_of)]):
    # ok: caller-value-in-dangerous-place
    return httpx.get(settings.partner_address).json()


@router.get("/api/fixed")
def fixed(name: str):
    # ok: caller-value-in-dangerous-place
    return httpx.get("https://example.com/list").json()


# ruleid: debug-on
debug_app = FastAPI(title="x", debug=True)
# ok: debug-on
app = FastAPI(title="x")
