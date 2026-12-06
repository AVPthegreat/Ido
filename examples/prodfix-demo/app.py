"""Demo shop: one endpoint, stdlib only. Run: python app.py (port 8080).

GET /report?day=2026-12-10 -> {"day": ..., "aov": ...}
GET /report?day=2026-12-25 -> 500 (no orders that day: ZeroDivisionError),
and the error is reported to Ido's production-error webhook.
"""

import json
import traceback
from urllib.parse import parse_qs
from wsgiref.simple_server import make_server

from error_reporter import report_error
from shop.orders import orders_for_day
from shop.pricing import average_order_value


def report(day):
    return {"day": day, "aov": average_order_value(orders_for_day(day))}


def application(environ, start_response):
    day = parse_qs(environ.get("QUERY_STRING", "")).get("day", ["2026-12-10"])[0]
    try:
        body, status = report(day), "200 OK"
    except Exception as exc:  # noqa: BLE001 - every crash is reported
        report_error(exc, traceback.format_exc())
        body, status = {"error": "internal error"}, "500 Internal Server Error"
    start_response(status, [("Content-Type", "application/json")])
    return [json.dumps(body).encode()]


if __name__ == "__main__":
    make_server("127.0.0.1", 8080, application).serve_forever()
