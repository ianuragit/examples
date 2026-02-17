# Unicommerce Stock Fetcher

Fetch current stock (inventory snapshots) for all SKUs across all warehouses from Unicommerce Uniware.

Two scripts are provided:

| Script | API | Best for |
|--------|-----|----------|
| `unicommerce_stock.py` | REST API | Production use — auto-discovers all warehouses, supports paginated full catalog fetch |
| `unicommerce_stock_soap.py` | SOAP 1.9 | Legacy integrations or when REST is unavailable |

## Prerequisites

- Python 3.7+
- No external dependencies (uses only stdlib: `urllib`, `json`, `xml`, `csv`)

## Quick Start

```bash
# REST API — fetch stock for all SKUs across all warehouses
python unicommerce_stock.py

# SOAP API — fetch stock (last 24h of updates)
python unicommerce_stock_soap.py
```

## REST API Script (`unicommerce_stock.py`)

### How it works

1. **Authenticates** via OAuth (`/oauth/token`) to get a bearer token
2. **Discovers all warehouses** via facility search (`/services/rest/v1/facility/search`)
3. **Fetches inventory** for each warehouse using either:
   - **Inventory Snapshot API** (default) — fast, up to 10,000 SKUs per call
   - **Search Items API** (`--use-search-api`) — paginated, unlimited SKUs, includes item names

### Usage

```bash
# All stock, all warehouses (uses inventory snapshot API)
python unicommerce_stock.py

# Export to CSV
python unicommerce_stock.py --output stock_report.csv

# Only recently updated SKUs (last 2 hours)
python unicommerce_stock.py --updated-since 120

# Specific SKUs only
python unicommerce_stock.py --skus SKU001 SKU002 SKU003

# Use paginated search API (slower but gets item names, no SKU limit)
python unicommerce_stock.py --use-search-api

# Override credentials via environment variables
UC_TENANT=mytenant UC_USERNAME=myuser UC_API_KEY=mykey python unicommerce_stock.py
```

### Output columns

| Column | Description |
|--------|-------------|
| Facility | Warehouse/facility code |
| SKU | Item type SKU code |
| Stock | Current available inventory |
| OpenSale | Units on active sale orders |
| OpenPO | Units on open purchase orders |
| Blocked | Inventory blocked |
| Virtual | Virtual inventory count |

## SOAP API Script (`unicommerce_stock_soap.py`)

Uses the SOAP 1.9 endpoint with WS-Security authentication.

```bash
# Default: last 24h of inventory updates
python unicommerce_stock_soap.py

# Specific SKUs
python unicommerce_stock_soap.py --skus RRR02 AGS-CP-569

# Export to CSV
python unicommerce_stock_soap.py --output stock.csv
```

## Configuration

Default credentials are embedded in the scripts. Override via CLI args or environment variables:

| Env Variable | CLI Flag | Description |
|-------------|----------|-------------|
| `UC_TENANT` | `--tenant` | Unicommerce tenant name |
| `UC_USERNAME` | `--username` | API username |
| `UC_API_KEY` | `--api-key` | API key / password |

## API Reference

- [Get Inventory Snapshot (REST)](https://documentation.unicommerce.com/docs/inventory-snapshot.html)
- [Search Items](https://documentation.unicommerce.com/docs/search-itemtype.html)
- [Search Facility](https://documentation.unicommerce.com/docs/facility-search.html)
- [Authentication (OAuth)](https://documentation.unicommerce.com/docs/oauth.html)
- [SOAP API](https://support.unicommerce.com/index.php/knowledge-base/get-inventory-snapshot/)
