"""Report storage in Google Drive through the Apps Script web app (the same one that receives status callbacks).

A GitHub Actions run forgets everything when it ends, so a report that must be appended to later is kept in Drive:
"Amazon Review Reports/<email>/<product>.xlsx". The web app maps (email + product) to that file; this module only
speaks its small JSON protocol (drive_lookup / drive_download / drive_save). Used only when the form's "Append"
box is ticked; otherwise nothing is read from or written to Drive.
"""
import base64
import hashlib
import json
import logging
import os
from urllib.request import Request, urlopen

log = logging.getLogger("az")


def report_key(email, asin):
    """Stable id of one report: the same person asking for the same product (ASIN) always gets the same file."""
    return hashlib.sha256(f"{str(email).strip().lower()}|{str(asin).strip().upper()}".encode("utf-8")).hexdigest()


def _post(payload, timeout=120):
    url = os.environ.get("SHEETS_CALLBACK_URL", "")
    secret = os.environ.get("SHEETS_CALLBACK_SECRET", "")
    if not url.startswith("https://") or not secret:
        raise RuntimeError("SHEETS_CALLBACK_URL / SHEETS_CALLBACK_SECRET are not configured")
    body = json.dumps({**payload, "secret": secret}).encode("utf-8")
    req = Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    with urlopen(req, timeout=timeout) as resp:
        out = json.loads(resp.read().decode("utf-8"))
    if not out.get("ok"):
        raise RuntimeError(f"Drive request rejected: {out.get('error', 'unknown error')}")
    return out


def lookup(email, asin):
    """The stored record for this email + product, or None when there is no stored report yet."""
    out = _post({"action": "drive_lookup", "email": email, "key": report_key(email, asin)})
    return out.get("record") if out.get("found") else None


def download(file_id):
    return base64.b64decode(_post({"action": "drive_download", "file_id": file_id})["data"])


def save(email, asin, request_id, product_url, product_name, file_name, data):
    """Create or update (in place) the stored report. Returns the record."""
    out = _post({"action": "drive_save", "email": email, "key": report_key(email, asin), "request_id": request_id,
                 "product_url": product_url, "product_name": product_name, "file_name": file_name,
                 "data": base64.b64encode(data).decode("ascii")}, timeout=300)
    return out.get("record")


def fetch_existing(email, asin, target_path):
    """Download the stored report to `target_path`. Returns the record, or None when nothing is stored
    (the run then simply starts a fresh report)."""
    record = lookup(email, asin)
    if not record:
        return None
    with open(target_path, "wb") as fh:
        fh.write(download(record["file_id"]))
    return record
