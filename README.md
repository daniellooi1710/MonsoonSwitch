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

Open the local URL Streamlit prints. **Story demo** plays the 36-order Selangor flood day from 08:00 to close in about three minutes. **Manual workspace** opens the interactive dispatcher rehearsal. Both modes run offline. Set the API variables listed in `.env.example` in the launching environment to enable live incident interpretation and investigation.

See the [project brief](PROJECT_BRIEF.md), [architecture](docs/architecture.md), [demo script](docs/demo.md) and [current limitations](docs/limitations.md).
