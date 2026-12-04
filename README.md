# Small Business MRP

> Lightweight MRP and cash-closing app for a small business: imports sales, closes the day, tracks payments and forecasts demand.

![domain](https://img.shields.io/badge/domain-Operations-0A66C2)
![status](https://img.shields.io/badge/status-portfolio-555)
![license](https://img.shields.io/badge/license-MIT-blue)

**Domain:** Operations · Forecasting  ·  **Topics:** `mrp` `small-business` `fastapi` `vue` `forecasting`

---

## 1. Problem

Small shops manage stock, daily cash closing and supplier payments by hand.

## 2. Approach

FastAPI backend with parsers for point-of-sale exports, daily closing, payments, a simple demand forecast and PDF reports; Vue frontend with no build step.

## 3. Architecture

```mermaid
flowchart LR
  POS[POS exports] --> P[Parsers] --> DB[(SQLite)]
  DB --> CL[Daily closing] & PA[Payments] & FC[Forecast]
  CL & PA & FC --> R[PDF reports]
  UI[Vue frontend] --> API[FastAPI] --> DB
```

## 4. Key capabilities

- Sales import and parsing
- Daily cash closing
- Supplier payments
- Demand forecast
- PDF reports

## 5. Tech stack

Python · FastAPI · SQLite · Vue 3 (CDN)

## 6. Quickstart

```bash
cd mrp-app/backend && pip install -r requirements.txt
uvicorn app.main:app --reload    # open mrp-app/frontend/index.html
```

## 7. Project structure

| Path | Purpose |
|---|---|
| `mrp-app/backend/` | API, parsers, closing, forecast, reports |
| `mrp-app/frontend/` | Vue UI |

## 8. Design decisions

- Zero-build frontend so a non-technical owner can run it.

## 9. Status & data policy

Working tool. Code identifiers are in Spanish.

This repository is **data-agnostic**: it contains no client data, personal data, credentials or proprietary
datasets. Inputs are supplied by the user at runtime and are never committed.

## 10. Author & license

Built by **[Álvaro Vaquero Serantes](https://github.com/alvarovaqueroserantes)** — physicist turned AI solutions
engineer (AI FDE · AI Engineer · AI Solutions Architect).

License: MIT.
