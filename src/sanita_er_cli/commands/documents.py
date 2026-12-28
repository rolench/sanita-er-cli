"""``sanita-er documents``: reports, prescriptions and letters of the FSE."""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import click

from sanita_er_cli import people, validation
from sanita_er_cli.commands._common import limit_option, pass_app, profile_option
from sanita_er_cli.context import AppContext
from sanita_er_cli.errors import SaniError, UpstreamError, ValidationError
from sanita_er_cli.fse import Download, link_params
from sanita_er_cli.output import col, info
from sanita_er_cli.people import Person

PAGE = 50
ALL = "TUTTI"
COLUMNS = [
    col("id", "id"),
    col("date", "date"),
    col("type", "type", 34),
    col("description", "description", 44),
    col("issuer", "issuer", 30),
    col("status", "status", 20),
]
_UNSAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")
_SUFFIXES = {
    "application/pdf": ".pdf",
    "application/zip": ".zip",
    "application/xml": ".xml",
    "text/xml": ".xml",
    "image/jpeg": ".jpg",
    "image/png": ".png",
}


def document_view(raw: dict[str, Any], *, full: bool = False) -> dict[str, Any]:
    services = [p.get("Descrizione") for p in raw.get("prestazioni") or []]
    drugs = [f.get("descrizione") for f in raw.get("farmaci") or []]
    texts = [str(t) for t in [*services, *drugs] if t] or [str(raw.get("descrizione") or "")]
    result: dict[str, Any] = {
        "id": raw.get("id"),
        "date": str(raw.get("dataEmissione") or "")[:10] or None,
        "type": (raw.get("tipoDocumento") or {}).get("descrizione"),
        "description": " - ".join(texts) or None,
        "issuer": raw.get("ente") or (raw.get("emittente") or {}).get("descrizione"),
        "status": (raw.get("labelStato") or {}).get("descrizione"),
        "origin": raw.get("origine"),
        "downloadable": bool(raw.get("link")),
        "favourite": bool(raw.get("preferito")),
        "archived": bool(raw.get("archiviato")),
    }
    if full:
        doctor = raw.get("prescrittore") or {}
        name = f"{doctor.get('nome', '')} {doctor.get('cognome', '')}".strip()
        result.update(
            {
                "doctor": name or raw.get("medicoRefertante"),
                "unit": raw.get("strutturaErogante"),
                "priority": raw.get("priorita"),
                "diagnosticQuestion": raw.get("quesitoDiagnostico"),
                "visibility": (raw.get("visibilita") or {}).get("descrizione"),
                "note": raw.get("note"),
            }
        )
    return result


def iterate(app: AppContext, person: Person, query: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Every document that matches, page after page."""
    start = 1
    while True:
        data = app.fse.call(
            "documents.list",
            person=person.fiscal_code,
            params={"from": start, "to": start + PAGE - 1, **query},
        )
        rows = data.get("results") or []
        # The service ignores the dates for some categories (REFERTI): check them here too.
        yield from (r for r in rows if _in_period(r, query))
        start += PAGE
        if not rows or start > int(data.get("totalCount") or 0):
            return


def _in_period(raw: dict[str, Any], query: dict[str, Any]) -> bool:
    day = str(raw.get("dataEmissione") or "")[:10]
    start, end = str(query.get("dal") or "")[:10], str(query.get("al") or "9999")[:10]
    return start <= day <= end


def filters(fn: Any) -> Any:
    for option in (
        click.option("--tag", default=None, help="Only documents with this label."),
        click.option("--to", "until", default=None, metavar="DATE", help="Issued until."),
        click.option("--from", "since", default=None, metavar="DATE", help="Issued since."),
        click.option(
            "-c",
            "--category",
            default=ALL,
            show_default=True,
            help="A code from `documents categories`, e.g. REFERTI, LABORATORIO, PRESCRIZIONI.",
        ),
    ):
        fn = option(fn)
    return fn


def query(
    app: AppContext, category: str, since: str | None, until: str | None, tag: str | None
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "idMenu": "TAG" if tag else validation.identifier(category.upper(), what="category")
    }
    if since:
        result["dal"] = f"{validation.parse_date(since, app.today()).isoformat()}T00:00:00"
    if until:
        result["al"] = f"{validation.parse_date(until, app.today()).isoformat()}T23:59:59"
    if tag:
        result["tag"] = validation.free_text(tag, what="tag")
    return result


def details(app: AppContext, person: Person, document: str, origin: str) -> dict[str, Any]:
    data = app.fse.call(
        "documents.show",
        person=person.fiscal_code,
        path={"id": validation.identifier(document, what="document id")},
        params={"origine": validation.identifier(origin, what="origin")},
    )
    found = data.get("documento")
    if not isinstance(found, dict):
        raise UpstreamError("The FSE did not return the document", service="fse")
    return found


def fetch(app: AppContext, person: Person, raw: dict[str, Any]) -> Download:
    path, params = link_params(str(raw.get("link") or ""))
    if path != "/api/documenti/file" or not params:
        raise UpstreamError(
            f"Document {raw.get('id')} has no file to download", service="fse", reason="noFile"
        )
    return app.fse.download("documents.file", person=person.fiscal_code, params=params)


def store(directory: Path, name: str, content: bytes) -> Path:
    """Write a file readable by the owner only, without ever replacing an existing one."""
    directory.mkdir(parents=True, exist_ok=True)
    clean = _UNSAFE_RE.sub("_", name).strip("._") or "document"
    stem, suffix = os.path.splitext(clean)
    for attempt in range(1000):
        target = directory / (f"{stem}-{attempt}{suffix}" if attempt else clean)
        try:
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
        return target
    raise ValidationError(f"Too many files called {clean} in {directory}")


def file_name(raw: dict[str, Any], file: Download) -> str:
    kind = validation.normalize(str((raw.get("tipoDocumento") or {}).get("descrizione") or ""))
    suffix = Path(file.filename or "").suffix.lower() or _SUFFIXES.get(file.content_type, "")
    day = str(raw.get("dataEmissione") or "")[:10]
    return f"{day}_{kind.replace(' ', '-') or 'documento'}_{raw.get('id')}{suffix}"


def out_option(fn: Any) -> Any:
    return click.option(
        "-o",
        "--out",
        type=click.Path(file_okay=False, path_type=Path),
        default=Path(),
        envvar="SANITA_ER_DOWNLOAD_DIR",
        show_default="SANITA_ER_DOWNLOAD_DIR, or the current folder",
        help="Folder for the files (created if missing). Existing files are never replaced.",
    )(fn)


origin_option = click.option(
    "--origin", default="SOLE", show_default=True, help="The `origin` shown by `documents list`."
)


@click.group("documents")
def group() -> None:
    """Medical documents of the FSE: list, read the details, download."""


@group.command("list")
@profile_option
@filters
@click.option("--full", is_flag=True, help="Also show doctor and diagnostic question.")
@limit_option(20)
@pass_app
def list_(
    app: AppContext,
    as_profile: str | None,
    category: str,
    since: str | None,
    until: str | None,
    tag: str | None,
    full: bool,
    limit: int,
) -> None:
    """Documents, newest first."""
    wanted = query(app, category, since, until, tag)
    person = people.resolve(app.fse, as_profile)
    rows: list[dict[str, Any]] = []
    more = False
    for raw in iterate(app, person, wanted):
        if len(rows) == limit:
            more = True
            break
        rows.append(document_view(raw, full=full))
    app.printer.items(
        rows,
        COLUMNS,
        kind="documents",
        extra={"count": len(rows), "actingAs": person.label, "source": "fse"},
        more=more,
    )


@group.command("categories")
@profile_option
@pass_app
def categories(app: AppContext, as_profile: str | None) -> None:
    """The codes accepted by --category."""
    person = people.resolve(app.fse, as_profile)
    data = app.fse.call("documents.menu", person=person.fiscal_code)
    rows = [
        {"code": e.get("id"), "name": e.get("descrizione"), "parent": e.get("parentId")}
        for e in data.get("results") or []
    ]
    app.printer.items(
        rows,
        [col("code", "code"), col("name", "name"), col("parent", "parent")],
        kind="categories",
        extra={"actingAs": person.label},
    )


@group.command("show")
@click.argument("document")
@origin_option
@profile_option
@pass_app
def show(app: AppContext, document: str, origin: str, as_profile: str | None) -> None:
    """Every detail of one document, by the ID shown by `documents list`."""
    person = people.resolve(app.fse, as_profile)
    view = document_view(details(app, person, document, origin), full=True)
    app.printer.item({**view, "actingAs": person.label})


@group.command("download")
@click.argument("documents", nargs=-1)
@filters
@click.option("--all", "everything", is_flag=True, help="Every document that matches the filters.")
@origin_option
@out_option
@profile_option
@pass_app
def download(
    app: AppContext,
    documents: tuple[str, ...],
    category: str,
    since: str | None,
    until: str | None,
    tag: str | None,
    everything: bool,
    origin: str,
    out: Path,
    as_profile: str | None,
) -> None:
    """Download documents by ID, or with --all every one that matches the filters.

    \b
    sanita-er documents download 123456 -o ~/referti
    sanita-er documents download --all -c LABORATORIO --from 2025-01-01 -o ~/referti
    """
    if bool(documents) == everything:
        raise ValidationError("Give one or more document IDs, or --all with filters")
    wanted = query(app, category, since, until, tag)
    person = people.resolve(app.fse, as_profile)
    found = (
        iterate(app, person, wanted)
        if everything
        else (details(app, person, d, origin) for d in documents)
    )
    saved: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    for raw in found:
        if everything and not raw.get("link"):
            continue
        try:
            file = fetch(app, person, raw)
        except UpstreamError as exc:
            failed.append({"id": raw.get("id"), "error": exc.message})
            continue
        path = store(out, file_name(raw, file), file.content)
        saved.append({"id": raw.get("id"), "file": str(path.resolve()), "bytes": len(file.content)})
        info(f"saved {path}")
    app.printer.items(
        saved,
        [col("id", "id"), col("bytes", "bytes"), col("file", "file")],
        kind="files",
        extra={"count": len(saved), "failed": failed, "actingAs": person.label},
    )
    if failed:
        raise PartialDownload(len(failed))


class PartialDownload(SaniError):
    def __init__(self, count: int) -> None:
        super().__init__(f"{count} documents could not be downloaded", reason="partialDownload")
        self.exit_code = UpstreamError.exit_code


@group.command("exports")
@profile_option
@pass_app
def exports(app: AppContext, as_profile: str | None) -> None:
    """Bulk archives requested so far (request one with `documents request-export`)."""
    person = people.resolve(app.fse, as_profile)
    data = app.fse.call("documents.exports", person=person.fiscal_code)
    app.printer.items(
        list(data.get("results") or []),
        [],
        kind="exports",
        extra={"actingAs": person.label},
    )


@group.command("download-export")
@click.argument("export")
@out_option
@profile_option
@pass_app
def download_export(app: AppContext, export: str, out: Path, as_profile: str | None) -> None:
    """Download a bulk archive that is ready."""
    code = validation.identifier(export, what="export id")
    person = people.resolve(app.fse, as_profile)
    file = app.fse.download(
        "documents.export_file", person=person.fiscal_code, params={"idDocReq": code}
    )
    path = store(out, file.filename or f"fse-export-{code}.zip", file.content)
    app.printer.item(
        {"file": str(path.resolve()), "bytes": len(file.content), "actingAs": person.label}
    )


COMMANDS = [group]
