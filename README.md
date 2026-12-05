# Monsoon Switch

Streamlit dispatcher rehearsal for a simulated Malaysian grocery wholesaler.

| Path | Purpose |
| --- | --- |
| `app.py` | Streamlit dispatcher rehearsal |
| `data/` | Input data |
| `solver/` | Route and cost calculations |
| `checker/` | Independent validation |
| `agent/` | AI model integration |
| `tests/` | Automated tests |
| `docs/` | Project documentation |

From the project root in PowerShell:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m streamlit run app.py
.\.venv\Scripts\python.exe -m pytest
```

Open the local URL Streamlit prints. The rehearsal runs without an API key. The future live agent will read the variables listed in `.env.example`.

See the [project brief](PROJECT_BRIEF.md), [architecture](docs/architecture.md), [demo script](docs/demo.md) and [current limitations](docs/limitations.md).
