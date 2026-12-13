"""Report generator: pipeline payload -> HTML (always) and PDF (when WeasyPrint
with its system libraries is available — the worker container has them)."""
from __future__ import annotations

from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

TEMPLATES_DIR = Path(__file__).parent / "templates"

_env = Environment(
    loader=FileSystemLoader(str(TEMPLATES_DIR)),
    autoescape=select_autoescape(["html", "j2"]),
)


def _money(value) -> str:
    return "—" if value is None else f"{value:,.2f}"


def _signed_money(value) -> str:
    if value is None:
        return "—"
    return f"+{value:,.2f}" if value > 0 else (f"−{abs(value):,.2f}" if value < 0 else "0.00")


def _signed_pct(value) -> str:
    if value is None:
        return "new"
    return f"+{value:.1f}%" if value > 0 else (f"−{abs(value):.1f}%" if value < 0 else "0.0%")


_env.filters["money"] = _money
_env.filters["signed_money"] = _signed_money
_env.filters["signed_pct"] = _signed_pct


def render_html(payload: dict) -> str:
    template = _env.get_template("report.html.j2")
    return template.render(**payload)


def render_ledger_html(payload: dict) -> str:
    """Monthly expense report from the ledger template (ledger/pipeline.py)."""
    return _env.get_template("ledger_report.html.j2").render(**payload)


def render_pdf(html: str) -> bytes | None:
    """Return PDF bytes, or None when WeasyPrint isn't usable in this runtime."""
    try:
        from weasyprint import HTML  # noqa: PLC0415 — heavy optional dependency
    except Exception:
        return None
    try:
        return HTML(string=html).write_pdf()
    except Exception:
        return None
