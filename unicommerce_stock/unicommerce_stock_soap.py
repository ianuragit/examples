#!/usr/bin/env python3
"""
Unicommerce Stock Fetcher — SOAP API variant

Uses the SOAP/WSDL endpoint to fetch inventory snapshots.
This is for environments that require the legacy SOAP interface.

Usage:
    python unicommerce_stock_soap.py
    python unicommerce_stock_soap.py --skus SKU001 SKU002
    python unicommerce_stock_soap.py --updated-since 120 --output stock.csv
"""

import argparse
import base64
import csv
import os
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

# ---------------------------------------------------------------------------
# Default credentials
# ---------------------------------------------------------------------------
DEFAULT_TENANT = "neodocshealthcareprivatelimited"
DEFAULT_USERNAME = "nd_uniware"
DEFAULT_API_KEY = "e8558746-057e-4924-8f91-aba9314d1538"

SOAP_URL_TEMPLATE = (
    "https://{tenant}.unicommerce.com/services/soap/?version=1.9"
)

# SOAP namespaces
NS = {
    "soapenv": "http://schemas.xmlsoap.org/soap/envelope/",
    "ser": "http://uniware.unicommerce.com/services/",
    "SOAP-ENV": "http://schemas.xmlsoap.org/soap/envelope/",
}


def _build_soap_envelope(username, password, body_xml):
    """
    Build a complete SOAP 1.1 envelope with WS-Security UsernameToken.
    """
    nonce_bytes = os.urandom(16)
    nonce_b64 = base64.b64encode(nonce_bytes).decode("ascii")
    created = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")

    return f"""<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope
    xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/"
    xmlns:ser="http://uniware.unicommerce.com/services/">
  <soapenv:Header>
    <wsse:Security
        xmlns:wsse="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"
        xmlns:wsu="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"
        soapenv:mustUnderstand="1">
      <wsse:UsernameToken wsu:Id="UsernameToken-1">
        <wsse:Username>{username}</wsse:Username>
        <wsse:Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordText">{password}</wsse:Password>
        <wsse:Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary">{nonce_b64}</wsse:Nonce>
        <wsu:Created>{created}</wsu:Created>
      </wsse:UsernameToken>
    </wsse:Security>
  </soapenv:Header>
  <soapenv:Body>
    {body_xml}
  </soapenv:Body>
</soapenv:Envelope>"""


def _soap_request(url, envelope_xml, retries=3):
    """Send a SOAP request and return the parsed XML root."""
    headers = {
        "Content-Type": "text/xml; charset=utf-8",
        "SOAPAction": "",
    }
    data = envelope_xml.encode("utf-8")
    req = Request(url, data=data, headers=headers, method="POST")

    last_error = None
    for attempt in range(retries):
        try:
            with urlopen(req, timeout=120) as resp:
                return ET.fromstring(resp.read())
        except (HTTPError, URLError, TimeoutError) as exc:
            last_error = exc
            if attempt < retries - 1:
                wait = 2 ** (attempt + 1)
                print(f"  [retry {attempt + 1}/{retries}] SOAP request failed: {exc} — retrying in {wait}s …")
                time.sleep(wait)

    raise RuntimeError(f"SOAP request failed after {retries} attempts: {last_error}")


def _find_text(element, tag, default=""):
    """Find text of a child tag (namespace-aware)."""
    child = element.find(f"ser:{tag}", NS)
    if child is None:
        # Try without namespace
        child = element.find(tag)
    if child is not None and child.text:
        return child.text.strip()
    return default


# ---------------------------------------------------------------------------
# Get Inventory Snapshot via SOAP
# ---------------------------------------------------------------------------
def get_inventory_snapshot_soap(soap_url, username, password,
                                sku_list=None, updated_since_minutes=None):
    """
    Call GetInventorySnapshotRequest via SOAP.
    """
    item_types_xml = ""
    if sku_list:
        items = "\n".join(
            f"        <ser:ItemType><ser:ItemSKU>{sku}</ser:ItemSKU></ser:ItemType>"
            for sku in sku_list
        )
        item_types_xml = f"      <ser:ItemTypes>\n{items}\n      </ser:ItemTypes>"

    updated_xml = ""
    if updated_since_minutes is not None:
        updated_xml = f"      <ser:UpdatedSinceInMinutes>{int(updated_since_minutes)}</ser:UpdatedSinceInMinutes>"

    body = f"""    <ser:GetInventorySnapshotRequest>
{item_types_xml}
{updated_xml}
    </ser:GetInventorySnapshotRequest>"""

    envelope = _build_soap_envelope(username, password, body)
    root = _soap_request(soap_url, envelope)

    # Parse response — register all relevant namespaces
    for prefix, uri in NS.items():
        ET.register_namespace(prefix, uri)

    # Find the response body
    body_elem = root.find(f".//{{{NS['ser']}}}GetInventorySnapshotResponse")
    if body_elem is None:
        # Try alternate namespace patterns
        body_elem = root.find(".//{http://uniware.unicommerce.com/services/}GetInventorySnapshotResponse")
    if body_elem is None:
        # Dump XML for debugging
        raw = ET.tostring(root, encoding="unicode")
        raise RuntimeError(f"Could not parse GetInventorySnapshotResponse from:\n{raw[:2000]}")

    successful = _find_text(body_elem, "Successful", "false")
    if successful.lower() != "true":
        raw = ET.tostring(body_elem, encoding="unicode")
        raise RuntimeError(f"SOAP API returned unsuccessful:\n{raw[:2000]}")

    snapshots = []
    snap_container = body_elem.find(f"{{{NS['ser']}}}InventorySnapshots")
    if snap_container is None:
        snap_container = body_elem.find("{http://uniware.unicommerce.com/services/}InventorySnapshots")
    if snap_container is None:
        return snapshots

    for snap_elem in snap_container:
        snapshots.append({
            "itemTypeSKU": _find_text(snap_elem, "ItemSKU"),
            "inventory": int(_find_text(snap_elem, "Inventory", "0")),
            "openSale": int(_find_text(snap_elem, "OpenSale", "0")),
            "openPurchase": int(_find_text(snap_elem, "OpenPurchase", "0")),
            "putawayPending": int(_find_text(snap_elem, "PutawayPending", "0")),
            "inventoryBlocked": int(_find_text(snap_elem, "InventoryBlocked", "0")),
        })

    return snapshots


def print_stock_table(rows):
    """Print a human-readable stock summary."""
    if not rows:
        print("\nNo stock data returned.")
        return

    w_sku = max(len(r["itemTypeSKU"]) for r in rows)
    w_sku = max(w_sku, 10)

    header = (
        f"{'SKU':<{w_sku}}  "
        f"{'Stock':>8}  {'OpenSale':>8}  {'OpenPO':>8}  "
        f"{'Blocked':>8}  {'Putaway':>8}"
    )
    print(f"\n{'=' * len(header)}")
    print(header)
    print(f"{'=' * len(header)}")

    for r in rows:
        print(
            f"{r['itemTypeSKU']:<{w_sku}}  "
            f"{r['inventory']:>8}  {r['openSale']:>8}  {r['openPurchase']:>8}  "
            f"{r['inventoryBlocked']:>8}  {r['putawayPending']:>8}"
        )

    print(f"{'=' * len(header)}")
    print(f"Total SKUs: {len(rows)}")


def export_csv(rows, filepath):
    """Export to CSV."""
    if not rows:
        print("No data to export.")
        return

    fieldnames = [
        "itemTypeSKU", "inventory", "openSale", "openPurchase",
        "putawayPending", "inventoryBlocked",
    ]
    with open(filepath, "w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    print(f"\nCSV exported to: {filepath}")


def parse_args():
    parser = argparse.ArgumentParser(
        description="Fetch stock via Unicommerce SOAP API.",
    )
    parser.add_argument(
        "--tenant", default=DEFAULT_TENANT,
        help="Unicommerce tenant name (default: %(default)s)",
    )
    parser.add_argument(
        "--username", default=DEFAULT_USERNAME,
        help="SOAP username (default: %(default)s)",
    )
    parser.add_argument(
        "--api-key", default=DEFAULT_API_KEY,
        help="API key (used as SOAP password)",
    )
    parser.add_argument(
        "--output", "-o", default=None,
        help="Export CSV path",
    )
    parser.add_argument(
        "--skus", nargs="*", default=None,
        help="Specific SKU codes to query",
    )
    parser.add_argument(
        "--updated-since", type=int, default=None,
        help="Only SKUs updated within last N minutes (max 1440)",
    )
    return parser.parse_args()


def main():
    args = parse_args()

    tenant = os.environ.get("UC_TENANT", args.tenant)
    username = os.environ.get("UC_USERNAME", args.username)
    api_key = os.environ.get("UC_API_KEY", args.api_key)

    soap_url = SOAP_URL_TEMPLATE.format(tenant=tenant)

    print("=" * 60)
    print("  Unicommerce Stock Fetcher (SOAP)")
    print(f"  Endpoint: {soap_url}")
    print(f"  User    : {username}")
    print("=" * 60)

    # If no SKUs and no updated-since, default to last 1440 min (24h)
    updated_since = args.updated_since
    skus = args.skus
    if not skus and updated_since is None:
        print("\nNo SKUs or time filter specified — defaulting to last 1440 minutes (24h).")
        updated_since = 1440

    try:
        rows = get_inventory_snapshot_soap(
            soap_url, username, api_key,
            sku_list=skus,
            updated_since_minutes=updated_since,
        )
    except RuntimeError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        sys.exit(1)

    print_stock_table(rows)

    if args.output:
        export_csv(rows, args.output)


if __name__ == "__main__":
    main()
