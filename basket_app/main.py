from __future__ import annotations

import csv
import io
import logging
from contextlib import asynccontextmanager
from datetime import date
from typing import Annotated
from urllib.parse import unquote
from uuid import UUID

import jwt
import psycopg
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from psycopg_pool import PoolTimeout
from starlette.concurrency import run_in_threadpool

from basket_app.assistant import ask
from basket_app.config import CATALOG, DATASET, ROOT, Settings
from basket_app.excel_export import create_workbook
from basket_app.postgres import AccountChanged, Conflict, MissingRecord, PostgresStore
from basket_app.schemas import (
    AccessChange, AccountCreate, Checkout, Login, OrderStatus, OrderUpdate, PasswordChange,
    Product, ProductUpdate, Question, Record, RecordUpdate, Registration, Text,
)
from basket_app.security import COOKIE, DUMMY_HASH, HASHER, SESSION_AGE, decode_session, encode_session, verify_password
from basket_app.sources import read_google_catalog, read_tabular_source

LOGGER = logging.getLogger(__name__)
API = APIRouter(prefix="/api")
Limit = Annotated[int, Query(ge=1, le=500)]
Offset = Annotated[int, Query(ge=0, le=2**31 - 1)]


def store(request: Request) -> PostgresStore:
    return request.app.state.store


DB = Annotated[PostgresStore, Depends(store)]


def current_account(request: Request, db: DB):
    token = request.cookies.get(COOKIE)
    if token:
        try:
            account_id, version = decode_session(token, request.app.state.settings.secret_key)
        except (jwt.InvalidTokenError, ValueError, TypeError):
            pass
        else:
            account = db.account(account_id=account_id)
            if account and not account["blocked"] and account["session_version"] == version:
                return account
    raise HTTPException(401, "Sign in to continue.")


Session = Annotated[dict, Depends(current_account)]


def require(*roles):
    def check(account: Session):
        if account["role"] not in roles:
            raise HTTPException(403, "Your role does not have access to this action.")
        return account
    return check


Admin = Annotated[dict, Depends(require("admin"))]
Analyst = Annotated[dict, Depends(require("admin", "analyst"))]
Customer = Annotated[dict, Depends(require("customer"))]


def public_account(account):
    return {key: account[key] for key in ("id", "username", "role", "blocked", "created_at")}


def clear_session(request, response):
    response.delete_cookie(COOKIE, httponly=True, secure=request.app.state.settings.secure_cookies, samesite="strict")


@API.get("/status")
def status(request: Request):
    settings = request.app.state.settings
    return {"ready": True, "allow_registration": settings.allow_registration, "google_catalog_configured": bool(settings.google_sheet_url)}


@API.post("/auth/register", status_code=201)
def register(payload: Registration, request: Request, db: DB):
    if not request.app.state.settings.allow_registration:
        raise HTTPException(403, "Account registration is closed.")
    return db.create_account(payload.username, HASHER.hash(payload.password))


@API.post("/auth/login")
def login(payload: Login, request: Request, response: Response, db: DB):
    account = db.account(username=payload.username)
    valid = verify_password(account["password_hash"] if account else DUMMY_HASH, payload.password)
    if not account or not valid or account["blocked"]:
        raise HTTPException(401, "Invalid username or password, or the account is blocked.")
    settings = request.app.state.settings
    response.set_cookie(COOKIE, encode_session(account, settings.secret_key), max_age=SESSION_AGE,
                        secure=settings.secure_cookies, httponly=True, samesite="strict")
    return public_account(account)


@API.get("/auth/me")
def me(account: Session):
    return public_account(account)


@API.post("/auth/logout", status_code=204)
def logout(request: Request, response: Response):
    clear_session(request, response)


@API.post("/auth/password", status_code=204)
def password(payload: PasswordChange, request: Request, response: Response, account: Session, db: DB):
    if not verify_password(account["password_hash"], payload.current_password):
        raise HTTPException(400, "The current password is incorrect.")
    db.change_password(account, HASHER.hash(payload.new_password))
    clear_session(request, response)


@API.get("/admin/accounts")
def accounts(actor: Admin, db: DB, search: Text = "", limit: Limit = 25, offset: Offset = 0):
    return {"accounts": db.list_accounts(search, limit, offset)}


@API.post("/admin/accounts", status_code=201)
def create_account(payload: AccountCreate, actor: Admin, db: DB):
    return db.create_account(payload.username, HASHER.hash(payload.password), payload.role, actor)


@API.patch("/admin/accounts/{account_id}")
def change_access(account_id: UUID, payload: AccessChange, actor: Admin, db: DB):
    return db.modify_account(actor, account_id, **payload.model_dump())


@API.get("/admin/audit")
def audit(actor: Admin, db: DB, limit: Limit = 25, offset: Offset = 0):
    return {"events": db.list_audit(limit, offset)}


@API.get("/catalog")
def catalog(account: Session, db: DB, search: Text = "", limit: Limit = 25, offset: Offset = 0):
    data = db.catalog(search, limit=limit, offset=offset, include_inactive=account["role"] == "admin")
    return data


@API.post("/admin/catalog", status_code=201)
def create_product(payload: Product, actor: Admin, db: DB):
    return db.save_product(actor, payload.model_dump())


@API.patch("/admin/catalog/{product_id}")
def update_product(product_id: int, payload: ProductUpdate, actor: Admin, db: DB):
    return db.save_product(actor, payload.model_dump(exclude_none=True), product_id)


@API.get("/admin/resources/imports")
def resource_loads(actor: Admin, db: DB, limit: Limit = 25, offset: Offset = 0):
    return {"loads": db.resource_loads(limit, offset)}


@API.get("/admin/resources/inventory")
def stock_history(
    actor: Admin, db: DB, product_id: Annotated[int | None, Query(ge=1, le=2**31 - 1)] = None,
    order_id: UUID | None = None, limit: Limit = 25, offset: Offset = 0,
):
    return {"movements": db.inventory_history(product_id, order_id, limit, offset)}


@API.post("/orders", status_code=201)
def checkout(payload: Checkout, account: Customer, db: DB):
    return db.checkout(account, payload.request_id, payload.items)


@API.get("/orders/me")
def my_orders(account: Customer, db: DB, status: OrderStatus | None = None, limit: Limit = 25, offset: Offset = 0):
    return {"orders": db.orders(customer_id=account["id"], status=status, limit=limit, offset=offset)}


@API.get("/orders")
def history(
    account: Analyst, db: DB, username: Text = "", status: OrderStatus | None = None,
    limit: Limit = 25, offset: Offset = 0,
):
    return {"orders": db.orders(username=username, status=status, limit=limit, offset=offset)}


@API.patch("/admin/orders/{order_id}")
def update_order(order_id: UUID, payload: OrderUpdate, actor: Admin, db: DB):
    return db.update_order_status(actor, order_id, payload.status)


@API.get("/orders/summary")
def order_summary(account: Analyst, db: DB):
    return db.order_summary()


def basket_filters(
    member_number: Annotated[int | None, Query(ge=1, le=2**31 - 1)] = None,
    item: Text = "",
    date_from: date | None = None,
    date_to: date | None = None,
    month: Annotated[int | None, Query(ge=1, le=12)] = None,
    year: Annotated[int | None, Query(ge=1, le=9999)] = None,
    min_basket_size: Annotated[int | None, Query(ge=1, le=2**31 - 1)] = None,
    max_basket_size: Annotated[int | None, Query(ge=1, le=2**31 - 1)] = None,
):
    filters = {key: str(value) for key, value in locals().items() if value is not None and value != ""}
    if year is not None:
        filters["year"] = f"{year:04d}"
    return filters


BasketFilters = Annotated[dict, Depends(basket_filters)]


@API.get("/summary")
def summary(account: Analyst, db: DB):
    return db.summary()


@API.get("/items")
def items(account: Analyst, db: DB):
    return {"items": db.item_names()}


@API.get("/records")
def records(account: Analyst, db: DB, filters: BasketFilters, limit: Limit = 25, offset: Offset = 0):
    return {"records": db.list_records(filters, limit=limit, offset=offset)}


@API.post("/records", status_code=201)
def create_record(payload: Record, actor: Admin, db: DB):
    db.create_record(**payload.model_dump(mode="json"))
    return {"created": True}


@API.patch("/records/{basket_id}/{item_id}")
def update_record(basket_id: int, item_id: int, payload: RecordUpdate, actor: Admin, db: DB):
    db.update_record(basket_id, item_id, payload.model_dump(mode="json", exclude_none=True))
    return {"updated": True}


@API.delete("/records/{basket_id}/{item_id}", status_code=204)
def delete_record(basket_id: int, item_id: int, actor: Admin, db: DB):
    db.delete_record(basket_id, item_id)


@API.get("/related")
def related(account: Analyst, db: DB, item: Text):
    return {"item": item, "recommendations": db.related_items(item)}


@API.post("/ask")
def ask_assistant(payload: Question, account: Session, request: Request, db: DB):
    return ask(db, request.app.state.settings, payload.question)


def attachment(content, content_type, filename):
    return Response(content, media_type=content_type, headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@API.get("/export.csv")
def export_csv(account: Analyst, db: DB, filters: BasketFilters):
    return attachment(db.export_csv(filters), "text/csv", "basket_records.csv")


@API.get("/export.xlsx")
def export_xlsx(actor: Admin, db: DB, filters: BasketFilters):
    content = create_workbook(db.excel_records(filters), db.catalog(all_rows=True, include_inactive=True))
    return attachment(content, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "market_basket_and_rag_products.xlsx")


async def csv_upload(request):
    if request.headers.get("content-type", "").split(";", 1)[0] not in {"text/csv", "application/octet-stream"}:
        raise HTTPException(415, "Send a UTF-8 CSV file.")
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > 5 * 1024 * 1024:
            raise HTTPException(413, "CSV files must be 5 MiB or smaller.")
        content.extend(chunk)
    return csv.DictReader(io.StringIO(content.decode("utf-8-sig"), newline=""), strict=True)


def uploaded_source(request: Request, fallback: str) -> str:
    name = unquote(request.headers.get("x-source-name", "")).replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = "".join(char for char in name if char.isprintable()).strip()
    return cleaned[:200] or fallback


@API.post("/import")
def import_sample(actor: Admin, db: DB):
    rows, report = db.clean_csv(DATASET)
    db.replace_baskets(rows, source=DATASET.name, skipped_rows=report["rejected_rows"], actor=actor)
    return {"report": report}


@API.put("/admin/baskets/import")
async def import_baskets(request: Request, actor: Admin, db: DB):
    reader = await csv_upload(request)
    source = uploaded_source(request, "Uploaded basket CSV")

    def load():
        rows, report = db.clean_basket_rows(reader)
        db.replace_baskets(rows, source=source, skipped_rows=report["rejected_rows"], actor=actor)
        return {"report": report}

    return await run_in_threadpool(load)


@API.put("/admin/catalog/import")
async def import_catalog(request: Request, actor: Admin, db: DB):
    reader = await csv_upload(request)
    source = uploaded_source(request, "Uploaded catalog CSV")
    return await run_in_threadpool(lambda: db.import_catalog(list(reader), source=source, actor=actor))


@API.post("/admin/catalog/sample")
def import_sample_catalog(actor: Admin, db: DB):
    return db.import_catalog(read_tabular_source(CATALOG), source=CATALOG.name, actor=actor)


@API.post("/admin/catalog/google-sheet")
def sync_google_catalog(request: Request, actor: Admin, db: DB):
    try:
        rows = read_google_catalog(request.app.state.settings.google_sheet_url)
    except RuntimeError as error:
        raise HTTPException(502, str(error)) from error
    return db.import_catalog(rows, source="Google Sheets catalog", actor=actor)


def create_app(settings: Settings | None = None):
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.settings = settings or Settings.load()
        database = PostgresStore(app.state.settings.database_url)
        try:
            await run_in_threadpool(database.open)
            await run_in_threadpool(database.migrate)
            app.state.store = database
            yield
        finally:
            await run_in_threadpool(database.close)

    app = FastAPI(title="Market Basket", lifespan=lifespan)
    app.include_router(API)

    @app.middleware("http")
    async def request_policy(request: Request, call_next):
        origin = request.headers.get("origin")
        if request.method not in {"GET", "HEAD", "OPTIONS"} and origin:
            if origin != f"{request.url.scheme}://{request.url.netloc}":
                return JSONResponse({"detail": "Requests must come from this site's origin."}, status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, error):
        details = [{"loc": entry["loc"], "msg": entry["msg"]} for entry in error.errors()]
        return JSONResponse({"detail": details}, status_code=422)

    def handle(status_code, message=None):
        async def handler(request, error):
            if status_code >= 500:
                LOGGER.error("Database request failed (%s)", type(error).__name__)
            return JSONResponse({"detail": message or str(error)}, status_code=status_code)
        return handler

    app.add_exception_handler(UnicodeDecodeError, handle(400, "The CSV must be valid UTF-8."))
    app.add_exception_handler(csv.Error, handle(400, "The CSV could not be parsed."))
    app.add_exception_handler(ValueError, handle(400))
    app.add_exception_handler(MissingRecord, handle(404))
    app.add_exception_handler(AccountChanged, handle(401))
    app.add_exception_handler(Conflict, handle(409))
    app.add_exception_handler(psycopg.IntegrityError, handle(409, "The change conflicts with existing data."))
    app.add_exception_handler(psycopg.DataError, handle(400, "One of the values is outside the supported range."))
    app.add_exception_handler(psycopg.OperationalError, handle(503, "Database temporarily unavailable. Please try again."))
    app.add_exception_handler(PoolTimeout, handle(503, "Database temporarily unavailable. Please try again."))

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(ROOT / "web" / "index.html")

    @app.get("/styles.css", include_in_schema=False)
    def stylesheet():
        return FileResponse(ROOT / "web" / "styles.css", media_type="text/css")

    @app.get("/app.js", include_in_schema=False)
    def javascript():
        return FileResponse(ROOT / "web" / "app.js", media_type="application/javascript")

    return app


app = create_app()
