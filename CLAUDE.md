# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Home Service Hub is a polyglot microservices platform for personal life management. It consists of three backend services, a frontend dashboard, and a shared infrastructure layer (Docker Compose).

## Public repository: invented data only

This repository is public. Nothing that describes a real person's money may enter it, in any form.

Never put any of these in code, tests, fixtures, sample files, documents, OpenSpec changes, commit messages, branch
names, pull request titles and descriptions, review comments or issues:

- a real trade, deposit, withdrawal, dividend, card purchase or statement line: its date together with its amount,
  quantity or price;
- a real balance, statement total, holding or position size;
- a real account number, card number or any part of one (last digits included), customer or member number;
- a real reference: wire or transfer reference, order id, authorisation code, confirmation number, invoice number;
- a real name, address, e-mail address, phone number, or a credential of any kind.

How to work with that:

- Invent every value in a test or an example. Keep the shape (column layout, date format, number of decimals, kind
  of row) and change the content. Do not shift, round or scale a real value; make a new one.
- Never copy from a production database, a copy of one, a dry-run output, a log, a statement or a broker export.
  A number that came out of a run against real data is real data.
- Reports, listings and before/after comparisons made from real data stay on the host, outside the repository.
  In a pull request or an issue, say what kind of thing was checked and how many, not which and how much.
- A market fact is not private: ticker symbols, public prices and exchange rates, market holidays.
- When a change replaces a value that should not have been there, describe the change neutrally and do not say
  which values were real.
- If you find such a value in the repository, do not quote it anywhere. Tell the owner the file and the kind of
  value, outside the repository.
- Write an invented identifier (account number, card number, wire reference, any long number) so that it starts
  with `0000`. The push check lets that form through and stops the shapes of real ones.
- Enable the push check once per clone: `sh tools/push-check/install.sh` (it covers every worktree). Before you
  open a pull request or an issue, or post a comment, run the text through
  `python3 tools/push-check/push_check.py --text <file>`. Details: `tools/push-check/README.md`.
- The check looks at shapes only. A push that passes can still carry a real amount, date or name; the rules above
  stay yours to keep.

## Calendar days

- Calendar days are Taipei days (Asia/Taipei); never take one from the host clock, `date.today()` or `toISOString()`.
- Open database engines only through `shared_lib.database` (`create_db_engine` / `create_taipei_engine`): every
  PostgreSQL session then runs in Asia/Taipei whatever the server's setting. Never call `create_engine` directly in
  service code.

## Branches

- After a pull request is merged, delete its branch: the remote branch and the local one. Check first that the
  remote branch still points at the merged head; if it moved, leave it and tell the owner.
- Never delete `main` or a `contrib/*` branch.

## Architecture

```
services/
  inventory-api/       # Java 21 / Spring Boot 4.0 — Gradle multi-module (item-service + common-library)
  accounting-service/  # Python 3.13 / FastAPI — financial transaction tracking
  stock-portfolio-service/  # Python 3.13 / FastAPI — Taiwan stock portfolio
frontend/              # Angular 21 + PrimeNG + Bootstrap 5
infra/                 # Docker Compose configs for observability stack
```

The Angular dev server proxies API calls via `frontend/proxy.conf.js`:
- `/api/items`, `/api/shopping-list` → inventory-api
- `/api/accounting` → accounting-service (path rewritten, strips `/api/accounting` prefix)
- `/api/portfolio` → stock-portfolio-service

All services connect to a shared PostgreSQL instance (separate databases per service). Observability is via OpenTelemetry → OTel Collector → Tempo/Loki/Prometheus/Grafana.

## Common Commands

### Infrastructure
```bash
cp .env.example .env          # first-time setup
docker compose up -d           # start Postgres, RabbitMQ, MinIO, LGTM stack
```

### Inventory API (Java/Spring Boot)
```bash
cd services/inventory-api
./gradlew :item-service:bootRun          # run the service
./gradlew :item-service:test             # run tests (uses H2 in-memory DB)
./gradlew :item-service:test --tests "com.inventory.item.SomeTest"  # single test
```

### Accounting Service (Python/FastAPI)
```bash
cd services/accounting-service
uvicorn app.main:app --port 8000         # run the service
pytest                                    # run all tests
pytest tests/unit/                        # unit tests only
pytest tests/integration/                 # integration tests only
pytest tests/unit/test_foo.py::test_name  # single test
```

### Stock Portfolio Service (Python/FastAPI)
```bash
cd services/stock-portfolio-service
uvicorn app.main:app --port 8001
pytest
pytest tests/unit/
pytest tests/integration/
```

Foreign holdings use the Phase 2 hybrid FX model: live market value is latest native close from `price_history` multiplied by the latest `fx_rates.rate_to_twd`, while cost basis stays frozen at the transaction/dividend row's `fx_rate_to_twd`. LSE `GBp` prices are stored as pence and divided by 100 on the read path before applying the GBP/TWD rate.

### Frontend (Angular)
```bash
cd frontend
npm install
npm start        # dev server (runs set-env.js then ng serve)
npm test         # tests via Vitest
npm run build    # production build
```

### All Services (PM2)
```bash
npx pm2 start ecosystem.config.js   # start all services at once
```

## Key Conventions

- **Environment**: All services read from the root `.env` file. The Gradle build auto-loads `.env` into `bootRun` and test tasks. The frontend's `proxy.conf.js` and `set-env.js` also read from root `.env`.
- **Python service structure**: Both Python services follow identical layout — `app/{main,database,tracing,models/,routers/,schemas/,services/}`.
- **Java structure**: Standard Spring layered architecture under `com.inventory.item` — controller → service → repository, with DTOs via MapStruct, Lombok for boilerplate.
- **Testing**: Java tests use H2 in-memory DB. Python tests are split into `unit/` and `integration/` directories.
- **Observability**: Each service has `tracing.py` or Spring auto-config for OpenTelemetry. Traces flow through the OTel Collector (ports 4317/4318).

## 前端視覺規則

完整條文在 `openspec/specs/frontend-design-system/spec.md`（「視覺規則：…」七條與「交付前視覺驗收」；歸檔前在 `openspec/changes/add-frontend-visual-rules/`）。已有 token 或測試涵蓋的規則以那邊為準，這裡只放摘要：

- 圓角用 `--radius-*` 或既有圓角白名單字面值，不新增級距；按鈕與輸入框用 `--radius-ctl`，`--radius-pill` 給藥丸型標籤與徽章、開關與進度條軌道及純圖示圓鈕（既有膠囊形篩選鈕與操作鈕、`sub-nav` chips 與 `stepper` 屬既有手稿造型，不列為違規）。
- 區塊與群組間距用 `--space-*`，不新增級距（`styles.scss` 的密度 token、8px 以下控制項微調與手稿固定間距除外）；組內間距小於組間間距。
- 對齊同一條基準線或邊線；每個區塊一個視覺重點，核心數字最顯眼；輔助文字對比至少 4.5:1。
- 不新增裝飾用的漸層與發光；陰影只用 elevation token；狀態不能只靠顏色；不編造功能。
- 手機與寬版的分界只有 760px（820px 是寬版）。
- 改前端畫面的 PR，完成前要用虛構種子資料在瀏覽器截圖：1440、820、390，淺色與深色各一。截圖不進 repo，也不貼進 PR；PR 只寫頁面、寬度、主題與結果。開不了瀏覽器就明說沒驗收。
