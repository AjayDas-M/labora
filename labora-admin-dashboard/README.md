# LABORA Admin Dashboard (frontend prototype)

Static HTML/CSS/JavaScript demo of the LABORA Admin module: Dashboard, Academic Structure and Users
(students and faculty, with profiles and CSV/Excel bulk import).

## Run locally
Open `index.html` in a browser. No build step, no dependencies to install.
To serve it instead: `python3 -m http.server` and visit http://localhost:8000

## Publish on GitHub Pages
Push the folder contents to a repository, then Settings → Pages → deploy from the `main` branch (root).

## Structure
```
index.html          page shell, loads the files below in order
css/styles.css      all styling (navy #002C49, slate #D6DEE4)
assets/logo.png     LABORA logo
js/data.js          in-memory sample data (DB) and derived selectors
js/ui.js            state, icons, shared UI helpers, table/pagination
js/views.js         Dashboard, Academic Structure, Users, profiles, forms
js/import.js        CSV/Excel import: parsing, validation, preview
js/main.js          event handlers and initial render
```
Scripts are plain (non-module) files and must load in the order shown in `index.html`.

## Important notes
- **Prototype only.** All data lives in `js/data.js` and in browser memory. Nothing is saved to a
  database; changes and imports are lost on refresh. Replace the `DB` object with real API calls
  to connect a backend.
- **Sample data.** Students, faculty, practicals, submissions and feedback in `js/data.js` are
  sample records written for the demo. Every number on screen is computed from them.
- **Internet access.** Google Fonts (Manrope, Inter) load from fonts.googleapis.com, and the
  SheetJS reader used for CSV/Excel import loads from cdnjs.cloudflare.com when a file is chosen.
  Without a connection the page still works, but with fallback fonts and without file import.
