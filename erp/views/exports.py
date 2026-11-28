"""Excel downloads. The table button on every screen sends what it shows and gets an .xlsx back."""
from __future__ import annotations

import json

from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, HttpResponseBadRequest
from django.views.decorators.http import require_POST

from cosmetics_erp.services.excel import BLUE, CONTENT_TYPE, workbook_bytes


def excel_response(filename: str, title: str, headers: list, rows: list, *, rtl: bool, fills=BLUE) -> HttpResponse:
    data = workbook_bytes(title, headers, rows, rtl=rtl, fills=fills)
    response = HttpResponse(data, content_type=CONTENT_TYPE)
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


def _is_texts(value) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


@login_required
@require_POST
def table_excel(request):
    """Format a table the browser already shows. Reads nothing from the database."""
    try:
        data = json.loads(request.body)
        title, headers, rows, rtl = data["title"], data["headers"], data["rows"], data["rtl"]
    except (ValueError, KeyError, TypeError):
        return HttpResponseBadRequest("Invalid table")
    if not (isinstance(title, str) and isinstance(rtl, bool) and _is_texts(headers)
            and isinstance(rows, list) and all(_is_texts(r) for r in rows)):
        return HttpResponseBadRequest("Invalid table")
    # The browser names the file itself, so that the name can be in Hebrew.
    return excel_response("table.xlsx", title, headers, rows, rtl=rtl)
