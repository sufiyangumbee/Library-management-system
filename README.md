# Library Management System

Library Management System helps turn a description of a system into a reviewed database design and SQL scripts. It uses an AI model to
gather requirements, compare database options, create and revise a design, and propose sample data. The design and
sample data are checked before SQL files are generated.

The project has two parts:

- **CLI workflow:** guides you through requirements, design, review, approval, and SQL generation.
- **Web app:** a FastAPI app with a small Library Management demo. The browser UI is for the library demo; project and
  design APIs are available to backend clients.

Supported SQL targets are PostgreSQL, MySQL/MariaDB, SQLite, and SQL Server. SQLite output is execution-tested by the
automated tests. Other database targets need validation on their real servers.

## Run the web app

Python 3.10+ is required for the web app.

```powershell
python -m pip install -r requirements-web.txt
python -m uvicorn dba_web.app:app --reload
```

Open <http://127.0.0.1:8000>. Demo accounts:

| Role | Username | Password |
|---|---|---|
| Librarian | `librarian` | `librarian123` |
| Member | `member` | `member123` |

The library demo supports books, copies, loans, fines, role-based access, and borrowing reports.

## Run the CLI

Python 3.9+ is required. The CLI uses Python's standard library; an AI provider must be configured for model-powered
steps.

```powershell
python -m dba_agent new
```

Describe the system when prompted and finish with a line containing only `.`. Continue a saved session with:

```powershell
python -m dba_agent resume
```

Configure an AI provider in `config.json` using one of the supplied `config.*.example.json` files. Keep API keys in
environment variables rather than committing them to the project.

The CLI saves sessions and generated design documents and SQL under `sessions/`. Review and approve a design before
generating its schema and sample-data scripts.

## Tests

Tests run offline with mocked AI responses:

```powershell
python -m unittest discover -s tests -q
python -m unittest discover -s tests_web -t . -q
```
