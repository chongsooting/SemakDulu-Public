import logging
import os
from collections.abc import Callable
from contextlib import asynccontextmanager, contextmanager
from importlib import import_module
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from . import auth, policy, verification
from .audit import events
from .database import initialize, transaction
from .evidence import email_input
from .fixtures import controlled_reader, reset_demo, seed_demo
from .models import ApiError, ApprovalInput, Login, ReaderInput, ReaderResult, VerificationInput
from .payments import classify_queue, payment_output, render_csv


log = logging.getLogger(__name__)
Reader = Callable[[ReaderInput], ReaderResult | dict]


def success(data):
    return {"success": True, "data": data, "error": None}


def failure(status, code, message):
    return JSONResponse(
        {"success": False, "data": None, "error": {"code": code, "message": message}},
        status_code=status,
        headers={"Cache-Control": "no-store"},
    )


def create_app(db_path=None, *, reader: Reader | None = None, demo_passwords=None, reader_mode=None):
    path = Path(db_path or os.environ.get("SEMAKDULU_DB", "semakdulu.sqlite"))
    mode = "injected" if reader is not None else (reader_mode or os.environ.get("SEMAKDULU_READER_MODE", "live"))
    if mode not in ("injected", "controlled", "live") or (mode == "injected" and reader is None):
        raise ValueError("Choose live or controlled demo Reader mode.")

    @asynccontextmanager
    async def lifespan(_app):
        passwords = demo_passwords if demo_passwords is not None else {
            "clerk": os.environ.get("SEMAKDULU_CLERK_PASSWORD"),
            "owner": os.environ.get("SEMAKDULU_OWNER_PASSWORD"),
        }
        if passwords.get("clerk") and passwords.get("clerk") == passwords.get("owner"):
            raise ValueError("Demo clerk and owner require distinct passwords.")
        initialize(path)
        with transaction(path) as db:
            auth.configure_users(db, passwords)
            if db.execute("SELECT 1 FROM demo_meta").fetchone() is None:
                seed_demo(db)
        yield

    app = FastAPI(title="SemakDulu", lifespan=lifespan)

    @app.middleware("http")
    async def prevent_api_caching(request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(ApiError)
    async def api_error(_request, exc):
        return failure(exc.status, exc.code, exc.args[0])

    @app.exception_handler(RequestValidationError)
    async def input_error(_request, _exc):
        return failure(422, "INVALID_INPUT", "Check the request fields and types.")

    @app.exception_handler(HTTPException)
    async def http_error(_request, exc):
        code = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}.get(exc.status_code, "HTTP_ERROR")
        response = failure(exc.status_code, code, str(exc.detail))
        if exc.headers:
            response.headers.update(exc.headers)
        return response

    @contextmanager
    def authorized(request, *, role=None, write=False):
        with transaction(path, write=write) as db:
            user = auth.authenticated(db, request.cookies.get(auth.COOKIE), role)
            yield db, user

    @app.post("/api/auth/login")
    def sign_in(payload: Login, response: Response):
        with transaction(path) as db:
            token, user = auth.login(db, payload)
        response.set_cookie(auth.COOKIE, token, max_age=auth.SESSION_SECONDS, httponly=True, samesite="strict")
        return success(user)

    @app.post("/api/auth/logout")
    def sign_out(request: Request, response: Response):
        with authorized(request, write=True) as (db, user):
            auth.logout(db, request.cookies[auth.COOKIE], user["id"])
        response.delete_cookie(auth.COOKIE, httponly=True, samesite="strict")
        return success({"logged_out": True})

    @app.get("/api/auth/me")
    def me(request: Request):
        with authorized(request) as (_, user):
            return success(user)

    @app.get("/api/vendors")
    def vendors(request: Request):
        with authorized(request) as (db, _):
            rows = []
            for vendor in db.execute("SELECT * FROM vendors ORDER BY id"):
                account = vendor["verified_account"]
                masked = "••••" + (account[-4:] if len(account) > 4 else "")
                rows.append({"id": vendor["id"], "name": vendor["name"], "bank_id": vendor["bank_id"],
                             "version": vendor["version"], "account_masked": masked})
            return success({"vendors": rows})

    @app.get("/api/emails")
    def emails(request: Request):
        with authorized(request) as (db, _):
            rows = db.execute("SELECT * FROM emails ORDER BY received_at, id")
            return success({"emails": [email_input(row).model_dump() for row in rows]})

    @app.post("/api/emails/{email_id}/analyze")
    def analyze(request: Request, email_id: str, response: Response):
        with authorized(request, write=True) as (db, user):
            replay = policy.replay_approved_analysis(db, email_id, user["id"])
            if replay is not None:
                response.headers["X-Reader-Mode"] = "replay"
                return success(replay)
            token, email = policy.begin_analysis(db, email_id, user["id"])
        # Release SQLite before calling the external Reader. The pending guard is already durable.
        try:
            if reader is not None:
                raw = reader(email)
            elif mode == "controlled":
                raw = controlled_reader(email)
            else:
                raw = import_module("app.reader").analyze_email(email)
            if isinstance(raw, ReaderResult):
                raw = raw.model_dump()
            result = ReaderResult.model_validate(raw, strict=True)
        except Exception as exc:
            # The exception may contain vendor or API data.
            log.warning("Reader analysis failed (%s)", type(exc).__name__)
            result = None
        with transaction(path) as db:
            analysis = policy.finish_analysis(db, email_id, token, result, user["id"], mode)
        if result is None:
            raise ApiError(503, "READER_UNAVAILABLE", "Reader unavailable. Affected payments require review.")
        if analysis["reader_status"] == "FAILED":
            raise ApiError(409, "INVALID_STATE", "Evidence changed during analysis. Affected payments require review.")
        response.headers["X-Reader-Mode"] = mode
        return success(analysis)

    @app.get("/api/dashboard")
    def dashboard(request: Request):
        with authorized(request) as (db, _):
            queue = list(classify_queue(db))
            eligible = [row for row, state in queue if state == "ELIGIBLE"]
            review = [row for row, state in queue if state == "REVIEW_REQUIRED"]
            total = sum(row["amount_minor"] for row, _ in queue)
            eligible_amount = sum(row["amount_minor"] for row in eligible)
            return success({
                "currency": "MYR", "total_amount_minor": total, "eligible_amount_minor": eligible_amount,
                "held_amount_minor": total - eligible_amount, "total_invoices": len(queue),
                "eligible_count": len(eligible), "held_count": len(queue) - len(eligible),
                "review_count": len(review), "review_amount_minor": sum(row["amount_minor"] for row in review),
            })

    @app.get("/api/invoices")
    def invoices(request: Request):
        fields = ("id", "vendor_id", "amount_minor", "currency", "status", "version")
        with authorized(request) as (db, _):
            return success({"invoices": [
                {**{field: row[field] for field in fields}, "eligibility": state}
                for row, state in classify_queue(db)
            ]})

    @app.get("/api/changes")
    def changes(request: Request):
        with authorized(request) as (db, _):
            rows = db.execute("SELECT * FROM change_requests ORDER BY created_at, id")
            holds = db.execute("SELECT id,vendor_id,email_id,state,reason FROM holds WHERE active=1 ORDER BY id")
            return success({"changes": [policy.change_data(row) for row in rows],
                            "holds": [dict(row) for row in holds]})

    @app.get("/api/changes/{change_id}")
    def change_detail(request: Request, change_id: str):
        with authorized(request) as (db, user):
            change = policy.get_change(db, change_id)
            contact = verification.trusted_contact(db, change) if user["role"] == "CLERK" else None
            master = db.execute(
                "SELECT verified_account AS account, bank_id FROM vendors WHERE id=?", (change["vendor_id"],),
            ).fetchone()
            invoice_evidence = db.execute(
                """SELECT e.account, e.bank_id, e.source, e.validation_status, e.evidence_status
                   FROM invoice_evidence e JOIN invoices i ON i.id=e.invoice_id
                   WHERE i.id=? AND i.vendor_id=? AND e.supplier_id=i.vendor_id
                         AND e.buyer_id=i.buyer_id AND e.document_id=i.id""",
                (change["invoice_id"], change["vendor_id"]),
            ).fetchone()
            return success({**policy.change_data(change), "trusted_contact": (
                {key: contact[key] for key in ("id", "version", "phone")} if contact else None
            ), "vendor_master": dict(master) if master else None,
                "invoice_evidence": dict(invoice_evidence) if invoice_evidence else None})

    @app.post("/api/changes/{change_id}/verify")
    def verify(request: Request, change_id: str, payload: VerificationInput):
        with authorized(request, role="CLERK", write=True) as (db, user):
            return success(verification.verify(db, change_id, payload, user["id"]))

    @app.post("/api/changes/{change_id}/approve")
    def approve(request: Request, change_id: str, payload: ApprovalInput):
        with authorized(request, role="OWNER", write=True) as (db, user):
            return success(verification.approve(db, change_id, payload, user["id"]))

    @app.get("/api/payments/manual")
    def manual(request: Request, output_id: str | None = None):
        with authorized(request, write=True) as (db, user):
            output = payment_output(db, "MANUAL", user["id"], output_id)
        if output is None:
            raise ApiError(409, "STALE_OUTPUT", "Generate a new payment output.")
        return success(output)

    @app.get("/api/payments/export")
    def export(request: Request, output_id: str | None = None):
        with authorized(request, write=True) as (db, user):
            output = payment_output(db, "CSV", user["id"], output_id)
        if output is None:
            raise ApiError(409, "STALE_OUTPUT", "Generate a new payment output.")
        return Response(render_csv(output["payments"]), media_type="text/csv", headers={
            "Content-Disposition": 'attachment; filename="semakdulu-payments.csv"',
            "X-Output-ID": output["output_id"],
        })

    @app.get("/api/audit")
    def audit(request: Request):
        with authorized(request) as (db, _):
            return success({"events": list(events(db))})

    @app.post("/api/demo/reset")
    def reset(request: Request, scenario: Literal["fraud", "legitimate"] | None = None):
        with authorized(request, role="OWNER", write=True) as (db, user):
            reset_demo(db, user["id"], scenario)
        return success({"reset": True})

    return app


app = create_app()
