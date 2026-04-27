# “Run with the right Python env” — explained simply

## One sentence

**Use the same `python.exe` that had `pip install` / `poetry install` run for this project.**  
If you use a different `python`, Windows might run “some other Python” that never got Pipecat — then you see **ModuleNotFoundError** or wrong versions.

## Analogy

Think of **Python** as an app and **packages** (Pipecat, FastAPI, …) as plugins installed **inside one copy** of that app.

- **Project venv** = a dedicated folder with *one* Python + *its own* plugins.  
- **System Python** = another copy with different (or no) plugins.

Running `python` from the Start menu might hit **system Python**. Running through **Poetry** or **your venv’s `python.exe`** hits the project’s copy — the one with Pipecat.

## What to run (pick one)

### A) Poetry (if you use it and `poetry install` succeeded)

From the project root (`speaking-meeting-bot`):

```powershell
poetry run python -m uvicorn api:app --port 7014
```

`poetry run` = “use this project’s virtualenv automatically.”

### B) A venv you created (e.g. `C:\venvs\meetingbaas`)

**Option 1 — full path (no activation, always correct):**

```powershell
C:\venvs\meetingbaas\Scripts\python.exe -m uvicorn api:app --port 7014
```

**Option 2 — activate, then `python`:**

```powershell
& C:\venvs\meetingbaas\Scripts\Activate.ps1
python -m uvicorn api:app --port 7014
```

After activation, `python` points at that venv until you close the terminal.

## How to check you’re on the right interpreter

```powershell
python -c "import pipecat; print(pipecat.__file__)"
```

If it prints a path under your **venv** or **Poetry cache**, good. If it errors or shows a random site-packages, wrong Python.

## Summary

| Wrong | Right |
|--------|--------|
| Random `python` from PATH | `poetry run python …` or venv’s `python.exe` |
| “It worked yesterday” but different terminal | Same activation / same full path every time |

Your `.env` file is read by the app **when it starts**; it does not choose *which* Python runs. **You** choose that by which `python` / `poetry run` you use.
