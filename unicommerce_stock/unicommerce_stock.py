#!/usr/bin/env python3
"""
Unicommerce Stock Fetcher

Fetches current stock (inventory snapshot) for all SKUs across all warehouses
using the Unicommerce REST API.

Usage:
    python unicommerce_stock.py

    # Override credentials via environment variables:
    UC_TENANT=mytenant UC_USERNAME=myuser UC_API_KEY=mykey python unicommerce_stock.py

    # Export to CSV:
    python unicommerce_stock.py --output stock_report.csv

    # Fetch only recently updated (last N minutes, max 1440):
    python unicommerce_stock.py --updated-since 60

    # Fetch specific SKUs:
    python unicommerce_stock.py --skus SKU001 SKU002 SKU003
"""

import argparse
import csv
import json
import sys
import time
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

# ---------------------------------------------------------------------------
# Default credentials (override via env vars or CLI args)
# ---------------------------------------------------------------------------
DEFAULT_TENANT = "neodocshealthcareprivatelimited"
DEFAULT_USERNAME = "nd_uniware"
DEFAULT_API_KEY = "e8558746-057e-4924-8f91-aba9314d1538"

BASE_URL_TEMPLATE = "https://{tenant}.unicommerce.com"


def _http_request(url, method="GET", headers=None, body=None, retries=3):
    """Make an HTTP request with retry logic."""
    headers = headers or {}
    data = body.encode("utf-8") if body else None
    if data and "Content-Type" not in headers:
        headers["Content-Type"] = "application/json"

    req = Request(url, data=data, headers=headers, method=method)

    last_error = None
    for attempt in range(retries):
        try:
            with urlopen(req, timeout=60) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (HTTPError, URLError, TimeoutError) as exc:
            last_error = exc
            if attempt < retries - 1:
                wait = 2 ** (attempt + 1)
                print(f"  [retry {attempt + 1}/{retries}] Request failed: {exc} — retrying in {wait}s …")
                time.sleep(wait)
    raise RuntimeError(f"HTTP request failed after {retries} attempts: {last_error}")


# ---------------------------------------------------------------------------
# 1. Authentication — obtain a bearer access-token
# ---------------------------------------------------------------------------
def authenticate(base_url, username, password):
    """
    Obtain an OAuth bearer token.

    Endpoint: GET /oauth/token?grant_type=password&client_id=my-trusted-client
              &username=<user>&password=<password>
    """
    params = urlencode({
        "grant_type": "password",
        "client_id": "my-trusted-client",
        "username": username,
        "password": password,
    })
    url = f"{base_url}/oauth/token?{params}"

    print(f"Authenticating as '{username}' …")
    resp = _http_request(url, method="GET")

    token = resp.get("access_token")
    if not token:
        raise RuntimeError(f"Authentication failed: {resp}")

    print(f"  Access token obtained (expires in {resp.get('expires_in', '?')}s)")
    return token


# ---------------------------------------------------------------------------
# 2. Fetch all facilities (warehouses)
# ---------------------------------------------------------------------------
def get_facilities(base_url, token):
    """
    Search for all enabled facilities.

    Endpoint: POST /services/rest/v1/facility/search
    """
    url = f"{base_url}/services/rest/v1/facility/search"
    headers = {
        "Authorization": f"bearer {token}",
        "Content-Type": "application/json",
    }
    body = json.dumps({
        "facilityStatus": "ENABLED",
        "fromDate": "2000-01-01T00:00:00.000Z",
        "toDate": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "dateType": "CREATED",
    })

    print("Fetching facility list …")
    resp = _http_request(url, method="POST", headers=headers, body=body)

    if not resp.get("successful"):
        errors = resp.get("errors", [])
        raise RuntimeError(f"Failed to fetch facilities: {errors}")

    facilities = resp.get("parties", [])
    codes = [f["facilityCode"] for f in facilities]
    print(f"  Found {len(codes)} facility(ies): {', '.join(codes)}")
    return codes


# ---------------------------------------------------------------------------
# 3a. Inventory snapshot for a single facility (up to 10 000 SKUs per call)
# ---------------------------------------------------------------------------
def get_inventory_snapshot(base_url, token, facility_code,
                           sku_list=None, updated_since_minutes=None):
    """
    Get inventory snapshot for one facility.

    Endpoint: POST /services/rest/v1/inventory/inventorySnapshot/get
    Headers : Facility: <code>
    """
    url = f"{base_url}/services/rest/v1/inventory/inventorySnapshot/get"
    headers = {
        "Authorization": f"bearer {token}",
        "Content-Type": "application/json",
        "Facility": facility_code,
    }

    payload = {}
    if sku_list:
        payload["itemTypeSKUs"] = sku_list
    if updated_since_minutes is not None:
        payload["updatedSinceInMinutes"] = int(updated_since_minutes)

    resp = _http_request(url, method="POST", headers=headers, body=json.dumps(payload))

    if not resp.get("successful"):
        errors = resp.get("errors", [])
        warnings = resp.get("warnings", [])
        print(f"  Warning for facility '{facility_code}': errors={errors}, warnings={warnings}")
        return []

    return resp.get("inventorySnapshots", [])


# ---------------------------------------------------------------------------
# 3b. Search items with inventory snapshot (paginated — works for ALL SKUs)
# ---------------------------------------------------------------------------
def search_items_with_inventory(base_url, token, facility_code, page_size=200):
    """
    Search all item types with inventory snapshots, paginated.

    Endpoint: POST /services/rest/v1/product/itemType/search
    """
    url = f"{base_url}/services/rest/v1/product/itemType/search"
    headers = {
        "Authorization": f"bearer {token}",
        "Content-Type": "application/json",
        "Facility": facility_code,
    }

    all_items = []
    offset = 0

    while True:
        payload = {
            "getInventorySnapshot": True,
            "displayLength": page_size,
            "displayStart": offset,
            "getCount": True,
        }
        resp = _http_request(url, method="POST", headers=headers, body=json.dumps(payload))

        if not resp.get("successful"):
            errors = resp.get("errors", [])
            print(f"  Warning during item search (offset={offset}): {errors}")
            break

        elements = resp.get("elements", [])
        if not elements:
            break

        all_items.extend(elements)
        total = resp.get("totalRecords", 0)
        offset += len(elements)
        print(f"  Facility '{facility_code}': fetched {offset}/{total} items …")

        if offset >= total:
            break

    return all_items


# ---------------------------------------------------------------------------
# 4. Main orchestration
# ---------------------------------------------------------------------------
def fetch_all_stock(tenant, username, api_key,
                    sku_list=None, updated_since_minutes=None,
                    use_search_api=False):
    """
    Authenticate, discover warehouses, and retrieve stock for every SKU.

    Returns a list of dicts, each representing one SKU + facility combination.
    """
    base_url = BASE_URL_TEMPLATE.format(tenant=tenant)

    # Step 1: Authenticate
    token = authenticate(base_url, username, api_key)

    # Step 2: Get all facilities
    facilities = get_facilities(base_url, token)
    if not facilities:
        print("No facilities found — nothing to do.")
        return []

    all_rows = []

    for facility in facilities:
        print(f"\nFetching stock for facility '{facility}' …")

        if use_search_api:
            # Use search API — returns ALL items (paginated), no SKU limit
            items = search_items_with_inventory(base_url, token, facility)
            for item in items:
                snap = item.get("inventorySnapshot", {}) or {}
                row = {
                    "facility": facility,
                    "itemTypeSKU": item.get("skuCode", ""),
                    "name": item.get("name", ""),
                    "inventory": snap.get("inventory", 0),
                    "openSale": snap.get("openSale", 0),
                    "openPurchase": snap.get("openPurchase", 0),
                    "putawayPending": snap.get("putawayPending", 0),
                    "inventoryBlocked": snap.get("inventoryBlocked", 0),
                    "pendingStockTransfer": snap.get("pendingStockTransfer", 0),
                    "vendorInventory": snap.get("vendorInventory", 0),
                    "virtualInventory": snap.get("virtualInventory", 0),
                    "pendingInventoryAssessment": snap.get("pendingInventoryAssessment", 0),
                }
                all_rows.append(row)
        else:
            # Use inventory snapshot API directly
            snapshots = get_inventory_snapshot(
                base_url, token, facility,
                sku_list=sku_list,
                updated_since_minutes=updated_since_minutes,
            )
            for snap in snapshots:
                row = {
                    "facility": facility,
                    "itemTypeSKU": snap.get("itemTypeSKU", ""),
                    "name": "",
                    "inventory": snap.get("inventory", 0),
                    "openSale": snap.get("openSale", 0),
                    "openPurchase": snap.get("openPurchase", 0),
                    "putawayPending": snap.get("putawayPending", 0),
                    "inventoryBlocked": snap.get("inventoryBlocked", 0),
                    "pendingStockTransfer": snap.get("pendingStockTransfer", 0),
                    "vendorInventory": snap.get("vendorInventory", 0),
                    "virtualInventory": snap.get("virtualInventory", 0),
                    "pendingInventoryAssessment": snap.get("pendingInventoryAssessment", 0),
                }
                all_rows.append(row)

        print(f"  → {len([r for r in all_rows if r['facility'] == facility])} SKUs collected.")

    return all_rows


def print_stock_table(rows):
    """Print a human-readable stock summary to stdout."""
    if not rows:
        print("\nNo stock data returned.")
        return

    # Column widths
    w_fac = max(len(r["facility"]) for r in rows)
    w_sku = max(len(r["itemTypeSKU"]) for r in rows)
    w_fac = max(w_fac, 10)
    w_sku = max(w_sku, 10)

    header = (
        f"{'Facility':<{w_fac}}  {'SKU':<{w_sku}}  "
        f"{'Stock':>8}  {'OpenSale':>8}  {'OpenPO':>8}  "
        f"{'Blocked':>8}  {'Virtual':>8}"
    )
    print(f"\n{'=' * len(header)}")
    print(header)
    print(f"{'=' * len(header)}")

    for r in rows:
        print(
            f"{r['facility']:<{w_fac}}  {r['itemTypeSKU']:<{w_sku}}  "
            f"{r['inventory']:>8}  {r['openSale']:>8}  {r['openPurchase']:>8}  "
            f"{r['inventoryBlocked']:>8}  {r['virtualInventory']:>8}"
        )

    print(f"{'=' * len(header)}")
    print(f"Total SKU-facility rows: {len(rows)}")


def export_csv(rows, filepath):
    """Export stock data to a CSV file."""
    if not rows:
        print("No data to export.")
        return

    fieldnames = [
        "facility", "itemTypeSKU", "name",
        "inventory", "openSale", "openPurchase",
        "putawayPending", "inventoryBlocked",
        "pendingStockTransfer", "vendorInventory",
        "virtualInventory", "pendingInventoryAssessment",
    ]

    with open(filepath, "w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    print(f"\nCSV exported to: {filepath}")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def parse_args():
    parser = argparse.ArgumentParser(
        description="Fetch current stock for all SKUs across all Unicommerce warehouses.",
    )
    parser.add_argument(
        "--tenant", default=DEFAULT_TENANT,
        help="Unicommerce tenant name (default: %(default)s)",
    )
    parser.add_argument(
        "--username", default=DEFAULT_USERNAME,
        help="API username (default: %(default)s)",
    )
    parser.add_argument(
        "--api-key", default=DEFAULT_API_KEY,
        help="API key / password",
    )
    parser.add_argument(
        "--output", "-o", default=None,
        help="Path to export CSV (e.g. stock_report.csv)",
    )
    parser.add_argument(
        "--skus", nargs="*", default=None,
        help="Specific SKU codes to query (space-separated). "
             "If omitted, all SKUs are fetched.",
    )
    parser.add_argument(
        "--updated-since", type=int, default=None,
        help="Only SKUs updated within the last N minutes (max 1440).",
    )
    parser.add_argument(
        "--use-search-api", action="store_true",
        help="Use the paginated Search Items API instead of the Inventory "
             "Snapshot API. Slower but returns item names and works for "
             "unlimited SKUs.",
    )
    return parser.parse_args()


def main():
    args = parse_args()

    # Allow env-var overrides
    import os
    tenant = os.environ.get("UC_TENANT", args.tenant)
    username = os.environ.get("UC_USERNAME", args.username)
    api_key = os.environ.get("UC_API_KEY", args.api_key)

    print("=" * 60)
    print("  Unicommerce Stock Fetcher")
    print(f"  Tenant : {tenant}")
    print(f"  User   : {username}")
    print("=" * 60)

    try:
        rows = fetch_all_stock(
            tenant=tenant,
            username=username,
            api_key=api_key,
            sku_list=args.skus,
            updated_since_minutes=args.updated_since,
            use_search_api=args.use_search_api,
        )
    except RuntimeError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        sys.exit(1)

    # Display results
    print_stock_table(rows)

    # Optionally export
    if args.output:
        export_csv(rows, args.output)

    return rows


if __name__ == "__main__":
    main()
