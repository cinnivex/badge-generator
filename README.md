# Employee Badge Generator

A self-serve web app that turns an employee's name, ID, photo, and years of
service into a print-ready ID-badge PDF — single badges on demand, or a whole
roster in bulk from a CSV. Built with Flask and rendered entirely server-side
(PyMuPDF + Pillow), with an in-browser background-removal option.

> **Demo project.** All company names and logos here are fictional
> (Northwind, Meridian, Everpeak, Cobalt, Summit) and exist only to show the
> multi-brand templating. Nothing in this repo is tied to a real organization.

## Features

- **Single badge** with a **live preview** that updates as you type, pick a
  brand, set tenure, and upload a photo.
- **Bulk mode** — upload a CSV plus a folder of photos and download a ZIP of
  every badge. Photos match by employee number (`1112` or `EMP1112`) or by name.
- **Tenure-based borders** — the badge border colour changes with years of
  service, including generated low-poly patterns at 20+ and 30+ years.
- **Background replacement** — remove a photo's background in the browser
  (MediaPipe) or upload an already-cut-out PNG and drop it onto a gradient.
- **Photo framing** — reposition/zoom the crop before generating.
- Automatic `EMP` prefixing, name-length auto-sizing, and EXIF orientation
  correction.

## Run locally

Requires Python 3.11+.

```bash
pip install -r requirements.txt
python app.py
```

Then open <http://localhost:5050>. (On Windows/Mac you can also double-click
`START (Windows).bat` / `START (Mac).command`, which install dependencies and
launch the app for you.)

## Deploy (hosted, shareable URL)

The app is a standard Flask WSGI app served by **gunicorn** — it runs on any
Python host. It's stateless (everything is generated in memory), so there's
nothing to configure beyond the start command.

**Render** (one blueprint, free tier):
1. Push this folder to a GitHub repo.
2. In Render, choose **New → Blueprint** and point it at the repo. `render.yaml`
   is picked up automatically.
3. Deploy. Render builds with `requirements.txt` and starts with the gunicorn
   command below.

**Railway / Fly / Heroku-style hosts:** the included `Procfile` is enough —
these platforms read it directly.

**Any host, manually:**
```bash
pip install -r requirements.txt
gunicorn app:app --workers 2 --threads 4 --timeout 300 --bind 0.0.0.0:$PORT
```

Notes:
- `$PORT` is supplied by the platform; bind to it and to `0.0.0.0`.
- The generous `--timeout 300` gives bulk ZIP generation room to finish on
  larger rosters.
- Free tiers often sleep when idle, so the first request after a quiet spell
  can take a few seconds to wake.

## CSV format (bulk mode)

Download the template from the app (**Bulk → template**), or match these
columns:

| Column | Notes |
|---|---|
| `Employee Name` | Printed on the badge, verbatim |
| `Employee Number` | `1112` or `EMP1112` — `EMP` is added if missing |
| `Years of Service` | Drives the border colour |

Name photos after the employee number (`1112.jpg` / `EMP1112.jpg`) or the
employee's name so they match automatically.

## Project layout

| Path | What it is |
|---|---|
| `app.py` | Flask app + the full rendering pipeline |
| `templates/index.html` | The single-page UI (form, live preview, bulk) |
| `templates_svg/` | One clean SVG per fictional brand |
| `requirements.txt`, `Procfile`, `render.yaml`, `runtime.txt` | Deploy config |
