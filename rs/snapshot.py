"""Retail Sales summaries published from the Unscatter platform.

The platform (on Unscatter's PC) builds a summary for one client and POSTs it to
/api/<slug>/publish when someone clicks "Publish to addon". This module checks it,
stores it in the instance folder, and turns it into CSV rows and a small bar chart.
Nothing here talks to the platform, Zoho, or any database: the app only shows what
was published.
"""
import gzip
import html
import io
import json
import os
import tempfile

KIND = "unscatter-retail-sales"
VERSION = 1
MAX_COMPRESSED = 8 * 1024 * 1024
MAX_JSON = 40 * 1024 * 1024

# url name -> page title
PAGES = {
    "open-orders": "Open orders",
    "receivables": "Receivables",
    "trend": "Sales trend",
    "match": "Order to invoice",
}

# CSV tables: name -> (snapshot key, [(column key, header), ...])
TABLES = {
    "open-orders": ("openOrders", [
        ("order", "Order"), ("customer", "Customer"), ("reason", "What's left"),
        ("status", "Source status"), ("date", "Order date"), ("daysOpen", "Days open"),
        ("total", "Order total"), ("invoiced", "Invoiced"), ("left", "Left to invoice"),
        ("invoices", "Invoices")]),
    "unpaid": ("unpaid", [
        ("invoice", "Invoice"), ("customer", "Customer"), ("status", "Status"),
        ("date", "Date"), ("due", "Due"), ("daysPastDue", "Days past due"),
        ("bucket", "Bucket"), ("total", "Total"), ("balance", "Balance")]),
    "aging": ("aging", [("bucket", "Days past due"), ("balance", "Balance"),
                        ("invoices", "Invoices")]),
    "top-balances": ("topBalances", [
        ("customer", "Customer"), ("balance", "Balance"), ("invoices", "Invoices"),
        ("oldestDaysPastDue", "Oldest (days)")]),
    "trend": ("trend", [("month", "Month"), ("ordered", "Ordered"), ("orders", "Orders"),
                        ("invoiced", "Invoiced"), ("invoices", "Invoices")]),
    "top-customers": ("topCustomers", [("customer", "Customer"), ("invoiced", "Invoiced"),
                                       ("invoices", "Invoices")]),
    "top-products": ("topProducts", [("item", "Item"), ("sku", "SKU"), ("quantity", "Qty"),
                                     ("sales", "Sales"), ("invoices", "Invoices")]),
    "orders-without-invoice": ("ordersWithoutInvoice", [
        ("order", "Order"), ("customer", "Customer"), ("status", "Status"),
        ("date", "Order date"), ("total", "Order total")]),
    "invoices-unlinked": ("invoicesUnlinked", [
        ("invoice", "Invoice"), ("customer", "Customer"), ("date", "Date"),
        ("orderNumber", "Order number on invoice"), ("total", "Total")]),
}

LIST_KEYS = {key for key, _ in TABLES.values()}


class Rejected(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code


def safe_slug(slug):
    return "".join(ch for ch in slug if ch.isalnum() or ch in "-_")


def file_name(slug):
    return "rs_%s.json" % safe_slug(slug)


def parse_upload(raw, encoding):
    """Body bytes (maybe gzip) -> summary dict, or raise Rejected."""
    if len(raw) > MAX_COMPRESSED:
        raise Rejected(413, "too large")
    if (encoding or "").lower() == "gzip":
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(raw)) as f:
                raw = f.read(MAX_JSON + 1)
        except OSError:
            raise Rejected(400, "bad gzip") from None
    if len(raw) > MAX_JSON:
        raise Rejected(413, "too large")
    try:
        snap = json.loads(raw.decode("utf-8"))
    except ValueError:
        raise Rejected(400, "not json") from None
    if not isinstance(snap, dict) or snap.get("kind") != KIND:
        raise Rejected(400, "not a Retail Sales summary")
    if int(snap.get("version") or 0) > VERSION:
        raise Rejected(400, "newer summary version than this app understands; update the app")
    if not isinstance(snap.get("metrics"), dict):
        raise Rejected(400, "missing metrics")
    for key in LIST_KEYS:
        if not isinstance(snap.get(key, []), list):
            raise Rejected(400, "%s must be a list" % key)
    return snap


def store(instance_path, slug, snap, received_at):
    """Save the summary, keeping the previous one as rs_<slug>.prev.json."""
    os.makedirs(instance_path, exist_ok=True)
    path = os.path.join(instance_path, file_name(slug))
    if os.path.exists(path):
        os.replace(path, path[:-5] + ".prev.json")
    snap = dict(snap, receivedAt=received_at)
    fd, tmp = tempfile.mkstemp(dir=instance_path, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(snap, f, separators=(",", ":"))
    os.replace(tmp, path)
    return snap


def load(instance_path, slug):
    try:
        with open(os.path.join(instance_path, file_name(slug)), encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def csv_rows(snap, table):
    """(header, rows) for a CSV download, or None if the table doesn't exist."""
    if not snap or table not in TABLES:
        return None
    key, cols = TABLES[table]
    rows = [[r.get(k, "") for k, _ in cols] for r in snap.get(key) or []]
    return [h for _, h in cols], rows


def bars_svg(months, width=760, height=220):
    """Side-by-side bars (ordered vs invoiced) per month as inline SVG; no JavaScript needed."""
    if not months:
        return ""
    top = max([max(float(m.get("ordered") or 0), float(m.get("invoiced") or 0)) for m in months]
              + [1.0])
    left, plot_h = 56, height - 48
    slot = (width - left - 8) / len(months)
    bar = max(4.0, min(22.0, slot * 0.36))
    parts = ['<svg viewBox="0 0 %d %d" role="img" aria-label="Ordered and invoiced by month" '
             'class="chart">' % (width, height)]
    for i in range(5):
        value = top * i / 4
        y = 10 + plot_h - plot_h * i / 4
        parts.append('<line x1="%d" x2="%d" y1="%.1f" y2="%.1f" class="grid"/>'
                     % (left, width - 8, y, y))
        parts.append('<text x="%d" y="%.1f" class="axis" text-anchor="end">$%s</text>'
                     % (left - 6, y + 4, _short(value)))
    for i, m in enumerate(months):
        x = left + slot * i + slot / 2
        for j, (key, cls) in enumerate((("ordered", "b1"), ("invoiced", "b2"))):
            v = float(m.get(key) or 0)
            h = plot_h * v / top
            parts.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" class="%s" rx="2">'
                         '<title>%s %s: $%s</title></rect>'
                         % (x - bar - 1 + j * (bar + 2), 10 + plot_h - h, bar, h, cls,
                            _month_label(m.get("month")), key, "{:,.2f}".format(v)))
        parts.append('<text x="%.1f" y="%d" class="axis" text-anchor="middle">%s</text>'
                     % (x, height - 8, _month_label(m.get("month"))[:3]))
    parts.append("</svg>")
    return "".join(parts)


def _short(v):
    if v >= 1_000_000:
        return "%.1fM" % (v / 1_000_000)
    if v >= 1000:
        return "%.0fK" % (v / 1000)
    return "%.0f" % v


def _month_label(v):
    """'2026-03-01' -> 'Mar 2026'. Anything else is escaped, since it goes into raw SVG."""
    months = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
    try:
        return "%s %d" % (months[int(str(v)[5:7]) - 1], int(str(v)[:4]))
    except (ValueError, IndexError):
        return html.escape(str(v or "")[:20])
