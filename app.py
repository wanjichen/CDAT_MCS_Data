from __future__ import annotations

import csv
import math
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from flask import Flask, render_template, request, send_file

BASE_DIR = Path(__file__).resolve().parent
CSV_PATH = BASE_DIR / "data" / "MCS_Data.csv"
DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200
TABLE_COLUMN_ORDER = [
    "prodgroup3",
    "dlcp_proc",
    "operation",
    "operation_name",
    "resource_",
    "metric_key",
    "euph",
    "gu",
    "mor",
    "lot_sampling",
    "mfg_stage",
    "common_name",
]

app = Flask(__name__)


class PrefixMiddleware:
    def __init__(self, app, prefix: str):
        self.app = app
        self.prefix = prefix.rstrip("/")

    def __call__(self, environ, start_response):
        path_info = environ.get("PATH_INFO", "")
        if self.prefix and path_info.startswith(self.prefix):
            environ["SCRIPT_NAME"] = self.prefix
            remaining = path_info[len(self.prefix):]
            environ["PATH_INFO"] = remaining if remaining else "/"
        return self.app(environ, start_response)


class DataStore:
    def __init__(self, csv_path: Path):
        self.csv_path = csv_path
        self.columns: list[str] = []
        self.rows: list[dict[str, Any]] = []
        self.filter_values: dict[str, list[str]] = {}
        self.last_refresh: str = ""
        self._mtime: float | None = None
        self._load()

    def _load(self) -> None:
        # Reset cached data.
        self.columns = []
        self.rows = []
        self.filter_values = {}

        self._mtime = self.csv_path.stat().st_mtime
        self.last_refresh = datetime.fromtimestamp(
            self._mtime
        ).strftime("%Y-%m-%d")

        with self.csv_path.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            source_columns = reader.fieldnames or []
            self.columns = [
                col for col in TABLE_COLUMN_ORDER if col in source_columns]

            for raw_row in reader:
                row = {k: (v or "").strip() for k, v in raw_row.items()}

                mor = self._to_float(row.get("mor", ""))
                euph = self._to_float(row.get("euph", ""))

                row["_mor"] = mor
                row["_euph"] = euph
                self.rows.append(row)

        for key in ["prodgroup3", "dlcp_proc", "operation", "resource_"]:
            values = sorted({row.get(key, "")
                            for row in self.rows if row.get(key, "")})
            self.filter_values[key] = values

    def refresh_if_changed(self) -> None:
        """Reload the CSV if its modification time changed."""
        try:
            current_mtime = self.csv_path.stat().st_mtime
        except FileNotFoundError:
            # Keep existing data if the file temporarily disappears.
            return

        if self._mtime is None or current_mtime != self._mtime:
            self._load()

    @staticmethod
    def _to_float(value: str) -> float | None:
        if not value:
            return None
        try:
            return float(value)
        except ValueError:
            return None


DATA = DataStore(CSV_PATH)

# Supports hosting under an IIS URL prefix like /CDAT_MCS_data.
URL_PREFIX = os.getenv("URL_PREFIX", "").strip()
if URL_PREFIX:
    app.wsgi_app = PrefixMiddleware(app.wsgi_app, URL_PREFIX)


@app.template_filter("num")
def num(value: Any, digits: int = 2) -> str:
    if isinstance(value, (int, float)):
        return f"{value:,.{digits}f}" if digits > 0 else f"{int(value):,}"
    return str(value)


@app.template_filter("pct")
def pct(value: Any) -> str:
    text = str(value).strip()
    if not text:
        return ""
    if text.endswith("%"):
        return text
    try:
        num_value = float(text)
    except ValueError:
        return text

    formatted = f"{num_value:.2f}".rstrip("0").rstrip(".")
    return f"{formatted}%"


@app.route("/")
def dashboard() -> str:
    # Ensure the dashboard reflects the latest CSV changes.
    DATA.refresh_if_changed()

    prodgroup3 = [v.strip()
                  for v in request.args.getlist("prodgroup3") if v.strip()]
    dlcp_proc = [v.strip()
                 for v in request.args.getlist("dlcp_proc") if v.strip()]
    operation = [v.strip()
                 for v in request.args.getlist("operation") if v.strip()]
    operation_name_search = request.args.get(
        "operation_name_search", "").strip().lower()
    resource_ = [v.strip()
                 for v in request.args.getlist("resource_") if v.strip()]

    sort_by = request.args.get("sort_by", "resource_")
    sort_dir = request.args.get("sort_dir", "asc")

    page = max(int(request.args.get("page", 1)), 1)
    page_size_raw = int(request.args.get("page_size", DEFAULT_PAGE_SIZE))
    page_size = min(max(page_size_raw, 10), MAX_PAGE_SIZE)

    filtered = DATA.rows

    if prodgroup3:
        prodgroup3_set = set(prodgroup3)
        filtered = [r for r in filtered if r.get(
            "prodgroup3") in prodgroup3_set]
    if dlcp_proc:
        dlcp_proc_set = set(dlcp_proc)
        filtered = [r for r in filtered if r.get("dlcp_proc") in dlcp_proc_set]
    if operation:
        operation_set = set(operation)
        filtered = [r for r in filtered if r.get("operation") in operation_set]
    if operation_name_search:
        filtered = [
            r for r in filtered
            if operation_name_search in (r.get("operation_name", "").lower())
        ]
    if resource_:
        resource_set = set(resource_)
        filtered = [r for r in filtered if r.get("resource_") in resource_set]

    descending = sort_dir == "desc"

    def sort_key(row: dict[str, Any]) -> Any:
        if sort_by == "mor":
            return row.get("_mor") if row.get("_mor") is not None else float("-inf")
        if sort_by == "euph":
            return row.get("_euph") if row.get("_euph") is not None else float("-inf")
        return (row.get(sort_by, "") or "").lower()

    filtered = sorted(filtered, key=sort_key, reverse=descending)

    total_rows = len(filtered)
    total_pages = max(math.ceil(total_rows / page_size), 1)
    page = min(page, total_pages)

    start_idx = (page - 1) * page_size
    end_idx = start_idx + page_size
    page_rows = filtered[start_idx:end_idx]

    request_params = {
        "prodgroup3": prodgroup3,
    "dlcp_proc": dlcp_proc,
        "operation": operation,
        "operation_name_search": operation_name_search,
        "resource_": resource_,
        "sort_by": sort_by,
        "sort_dir": sort_dir,
        "page_size": page_size,
    }

    return render_template(
        "index.html",
        columns=DATA.columns,
        rows=page_rows,
        filter_values=DATA.filter_values,
        last_refresh=DATA.last_refresh,
        total_rows=total_rows,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
        request_params=request_params,
    )


@app.route("/export-csv")
def export_csv():
    return send_file(
        CSV_PATH,
        as_attachment=True,
        download_name=CSV_PATH.name,
        mimetype="text/csv",
    )


if __name__ == "__main__":
    debug_mode = os.getenv("FLASK_DEBUG", "0") == "1"
    # When hosted behind IIS HttpPlatformHandler, IIS injects HTTP_PLATFORM_PORT.
    # Bind to it so IIS can reverse-proxy to this process.
    port = int(os.getenv("HTTP_PLATFORM_PORT", "5000"))
    app.run(host="127.0.0.1", port=port, debug=debug_mode)
