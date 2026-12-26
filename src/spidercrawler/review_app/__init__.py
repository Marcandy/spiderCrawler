"""Local review page (PLAN.md sections 4 and 7): approve, edit, or reject extractions.

Reads the JSON records directly and writes each decision as a new `reviews/*.json` record.
Every decision goes through `router.decide`, so the page cannot approve a blocked item or
accept an edit that fails the verifier. Website text is HTML-escaped (Jinja autoescape).
"""

import json
import secrets
from pathlib import Path
from urllib.parse import parse_qs

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from jinja2 import Environment, FileSystemLoader, select_autoescape

from spidercrawler.config import Config
from spidercrawler.detector import load_known
from spidercrawler.normalize import content_hash
from spidercrawler.records import (
    Attempt,
    Brief,
    Document,
    Extraction,
    Item,
    RecordConflictError,
    RecordStore,
    Review,
)
from spidercrawler.retrieval import IndexCache, related_items
from spidercrawler.router import DecisionRefusedError, decide, effective_status, is_publishable
from spidercrawler.verifier import RowContext

QUEUE_ORDER = ("blocked", "needs_attention", "ready_for_review")
LOCAL_HOSTS = {"127.0.0.1", "localhost", "testserver"}
_templates = Environment(
    loader=FileSystemLoader(Path(__file__).parent / "templates"),
    autoescape=select_autoescape(["html"]),
)


def create_app(records: RecordStore, config: Config, reviewer: str = "maintainer") -> FastAPI:
    app = FastAPI(title="spiderCrawler review", docs_url=None, redoc_url=None)
    # A random token per app instance, required on every POST: another website open in the
    # same browser cannot forge a decision (CSRF), because it cannot read this page.
    csrf_token = secrets.token_urlsafe(32)
    index = IndexCache(records, config.sources)  # built on first view, not per request

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        # Refuse DNS-rebinding requests: a hostile domain that resolves to 127.0.0.1.
        if request.url.hostname not in LOCAL_HOSTS:
            return HTMLResponse("local access only", status_code=403)
        return await call_next(request)

    def latest_extractions() -> dict[str, Extraction]:
        latest: dict[str, Extraction] = {}
        for ext in records.iter(Extraction):
            if ext.item_id not in latest or ext.created_at > latest[ext.item_id].created_at:
                latest[ext.item_id] = ext
        return latest

    def reviews_for(extraction_id: str) -> list[Review]:
        return sorted(
            (r for r in records.iter(Review) if r.extraction_id == extraction_id),
            key=lambda r: r.decided_at,
        )

    def saved_edit(reviews: list[Review]) -> dict | None:
        """The reviewer's own text, while it is the newest decision and so what publishes."""
        return reviews[-1].edited_output if reviews and reviews[-1].decision == "edit" else None

    def joined_text(docs: list[Document]) -> str:
        return "\n\n".join(d.text for d in docs)

    def context(ext: Extraction) -> tuple[Item, str, RowContext, list[Document]]:
        items = {i.id: i for i in records.iter(Item)}
        item = items[ext.item_id]
        docs = records.latest_documents(item.id).get(item.id, {})
        ordered = [docs[u] for u in item.doc_urls if u in docs]
        tables = {k.item.id: k.current_table for k in load_known(records).values()}
        prefix = next((s.rule_prefix for s in config.sources if s.id == item.source_id), "")
        row = RowContext(tables.get(item.id, item.table), item.title, item.row_date_literal, prefix)
        return item, joined_text(ordered), row, ordered

    def find(extraction_id: str) -> Extraction:
        for ext in records.iter(Extraction):
            if ext.id == extraction_id:
                return ext
        raise HTTPException(404, "no such extraction")

    def render_detail(
        ext: Extraction,
        error: str = "",
        edited: str = "",
        status: int = 200,
        *,
        submitted_by: str = "",
        note: str = "",
    ):
        item, _, row, docs = context(ext)
        reviews = reviews_for(ext.id)
        saved = saved_edit(reviews)
        current = saved or ext.output
        latest = latest_extractions()[ext.item_id]
        attempts = sorted(
            (a for a in records.iter(Attempt) if a.extraction_id == ext.id),
            key=lambda a: a.number,
        )
        briefs = sorted(
            (b for b in records.iter(Brief) if b.extraction_id == ext.id),
            key=lambda b: b.created_at,
        )
        html = _templates.get_template("detail.html").render(
            ext=ext,
            status=effective_status(ext, briefs),
            brief=briefs[-1] if briefs else None,
            attempts=attempts,
            links=related_items(
                item,
                index.get(),
                {i.id: i for i in records.iter(Item)},
                config.sources,
            ),
            item=item,
            row=row,
            docs=docs,
            source_matches=content_hash(joined_text(docs)) == ext.input_hash,
            reviews=reviews,
            error=error,
            output_json=edited or (json.dumps(current, indent=2) if current else ""),
            saved_edit=json.dumps(saved, indent=2) if saved else "",
            model_output=json.dumps(ext.output, indent=2) if ext.output else "",
            superseded_by=latest.id if latest.id != ext.id else None,
            publishable=latest.id == ext.id and is_publishable(reviews),
            reviewer=submitted_by or reviewer,
            note=note,
            can_approve=ext.queue_status != "blocked" and ext.output is not None,
            csrf_token=csrf_token,
        )
        return HTMLResponse(html, status_code=status)

    @app.get("/", response_class=HTMLResponse)
    def queue() -> str:
        items = {i.id: i for i in records.iter(Item)}
        briefs = list(records.iter(Brief))
        rows = []
        for ext in latest_extractions().values():
            reviews = reviews_for(ext.id)
            rows.append(
                {
                    "ext": ext,
                    "status": effective_status(ext, briefs),
                    "item": items.get(ext.item_id),
                    "decision": reviews[-1].decision if reviews else None,
                }
            )
        rows.sort(key=lambda r: (r["decision"] is not None, QUEUE_ORDER.index(r["status"])))
        return _templates.get_template("queue.html").render(rows=rows)

    @app.get("/extraction/{extraction_id}", response_class=HTMLResponse)
    def detail(extraction_id: str) -> HTMLResponse:
        return render_detail(find(extraction_id))

    @app.post("/extraction/{extraction_id}/decide")
    async def decide_route(extraction_id: str, request: Request):
        ext = find(extraction_id)
        try:
            body = (await request.body()).decode("utf-8")
            form = {k: v[0] for k, v in parse_qs(body, errors="strict").items()}
        except UnicodeDecodeError as exc:
            raise HTTPException(400, "form must be valid UTF-8") from exc
        token = form.get("csrf_token", "")
        if not token.isascii() or not secrets.compare_digest(token, csrf_token):
            raise HTTPException(403, "missing or wrong form token; reload the page")
        decision = form.get("decision", "")
        edited_text = form.get("edited_json", "")
        _, source_text, row, _ = context(ext)

        def correction(message: str) -> HTMLResponse:
            return render_detail(
                ext,
                message,
                edited_text,
                400,
                submitted_by=form.get("reviewer", ""),
                note=form.get("note", ""),
            )

        # Approving means the model's original output. Checked here as well as on the button,
        # because the page may have been opened before the edit was saved. A blocked output
        # falls through: `decide` never approves one, and its message is the accurate one.
        blocked = ext.queue_status == "blocked"
        if decision == "approve" and not blocked and saved_edit(reviews_for(ext.id)):
            return correction(
                "a saved edit is the current decision; approving would publish the model's "
                "original output instead. Nothing was changed. To keep the edit, do nothing. "
                "To return to the original, save it as an edit, or reject and then approve."
            )
        edited = None
        if decision == "edit":
            try:
                edited = json.loads(edited_text)
            except json.JSONDecodeError as exc:
                return correction(f"edited output is not valid JSON: {exc}")
        try:
            review = decide(
                ext,
                decision,
                form.get("reviewer") or reviewer,
                note=form.get("note", ""),
                edited=edited,
                source_text=source_text,
                row=row,
                rule_prefix=row.rule_prefix,
            )
        except DecisionRefusedError as exc:
            return correction(str(exc))
        try:
            records.write(review)
        except RecordConflictError:
            return render_detail(
                ext,
                "Another decision was saved in the same second. Your submission was not saved. "
                "Copy your draft, reload the page and review the history before trying again.",
                edited_text,
                409,
                submitted_by=review.reviewer,
                note=review.note,
            )
        return RedirectResponse(f"/extraction/{extraction_id}", status_code=303)

    return app
