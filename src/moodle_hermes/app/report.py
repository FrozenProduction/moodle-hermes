"""Standalone HTML sync report generator.

Every Moodle string is HTML-escaped so a course or filename containing markup can never execute
when the user opens the saved report in a browser.
"""
from __future__ import annotations

import html as html_mod


def render_html_report(manifest: dict) -> str:
    """Build a self-contained HTML report from a sync manifest."""
    rows: list[str] = []
    for course in manifest.get("courses") or []:
        if not isinstance(course, dict):
            continue
        rows.append(f"<h2>{html_mod.escape(str(course.get('name', '')))}</h2>")
        files = [f for f in course.get("files") or [] if isinstance(f, dict)]
        if not files:
            rows.append("<p class=muted>sem ficheiros</p>")
            continue
        rows.append("<table><tr><th>Aula</th><th>Ficheiro</th><th>O quê</th><th>KB</th></tr>")
        for item in files:
            size = int(item.get("bytes") or 0) / 1024
            rows.append("<tr><td>{}</td><td>{}</td><td>{}</td><td>{:.0f}</td></tr>".format(
                html_mod.escape(str(item.get("section", "")))[:40],
                html_mod.escape(str(item.get("name") or item.get("url", ""))),
                html_mod.escape(str(item.get("action", ""))),
                size,
            ))
        rows.append("</table>")
    totals = manifest.get("totals") or {}
    return (
        "<!DOCTYPE html><html lang=pt><meta charset=utf-8>"
        "<title>Moodle → Hermes</title>"
        "<style>body{font:14px/1.5 'Segoe UI Variable Text','Segoe UI',system-ui,sans-serif;"
        "max-width:60rem;margin:2rem auto;padding:0 1rem;color:#1b1b1b}"
        "h1{font-size:1.4rem}h2{font-size:1.05rem;margin-top:1.6rem}"
        "table{border-collapse:collapse;width:100%;font-size:.85rem}"
        "th,td{text-align:left;padding:.3rem .5rem;border-bottom:1px solid #e3e3e3}"
        "th{font-weight:600}.muted{color:#6b6b6b}</style>"
        f"<h1>Moodle → Hermes — {html_mod.escape(str(manifest.get('at', '')))}</h1>"
        f"<p class=muted>{html_mod.escape(str(manifest.get('base', '')))} · "
        f"{int(totals.get('downloaded') or 0)} novos · "
        f"{int(totals.get('revised') or 0)} revistos</p>"
        + "".join(rows) + "</html>"
    )
