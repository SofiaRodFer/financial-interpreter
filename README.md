# Financial Interpreter

A local-first application for importing, classifying, and reconciling financial transactions and organizing supporting documents. The backend uses Python and FastAPI. The financial interface and React document workspace run locally.

## Architecture

```mermaid
flowchart LR
  Files[Statement files] --> Import[Import and classification]
  Import --> Local[(SQLite)]
  Local --> Review[Review and reconciliation]
  Provider[Provider webhooks] --> Inbox[Durable inbox]
  Inbox --> Worker[Background worker]
  Worker --> Sync[Provider synchronization]
```

- Reimporting the same data uses stable source keys to avoid duplicate transactions. Monetary tests cover rounding and installment handling.
- The webhook inbox stores the minimum event data needed for processing. Duplicate deliveries share one inbox record, workers use leases, and failed events can be retried.
- PostgreSQL integration tests cover owner-scoped jobs and data access. The hosted architecture is under development.

## Run locally

Requires Python 3.11 or later and Node.js/npm for the document workspace. Run these commands from a fresh clone with an empty local database.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[dev,postgres,oci]'
npm --prefix frontend ci
make frontend
.venv/bin/financial-interpreter init
.venv/bin/financial-interpreter init-documents
make run
```

Open `http://127.0.0.1:8765`. External integrations require their own configuration. To try the workflow, open **Importar dados** and upload the [synthetic CSV](examples/synthetic-transactions.csv). For a command-line preview of the parsed records, run:

```sh
.venv/bin/financial-interpreter import-csv --file examples/synthetic-transactions.csv
```

## Run the tests

```sh
make test
```

The test harness isolates local storage and disables dotenv. PostgreSQL integration tests require a separate database configured for testing.
