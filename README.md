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

Open the local URL Streamlit prints. **Story demo** plays the 36-order Selangor flood day from 08:00 to 15:40 in about three minutes. **Manual workspace** opens the interactive four-order rehearsal at 08:20. Both modes run offline. Set the API variables listed in `.env.example` in the launching environment to enable live incident interpretation and investigation.

For a quick check in the terminal, run `.\.venv\Scripts\python.exe -m workflow.story_demo`. The closing line should show 23 approved trips and RM15,765 earned. The [demo guide](docs/demo.md#test-it-yourself) includes the dashboard test commands and expected figures.

See the [project brief](PROJECT_BRIEF.md), [architecture](docs/architecture.md), [demo script](docs/demo.md) and [current limitations](docs/limitations.md).
