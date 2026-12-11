# LABORA – Smart Programming Lab Record Management

LABORA is a role-based programming laboratory management and automated lab record generation platform built with **Django**, **Django REST Framework**, **JWT authentication**, and integrated web portals for **Admin**, **Faculty**, and **Student** users.

---

## Key Features

### Admin (`/portal/admin/`)
- **Institution Overview:** Live KPIs (academic years/batches, students, faculty, classrooms & subjects, practicals), classroom & subject overview table, and recent platform activity timeline.
- **Academic Structure:** Manage programmes (`Department`), academic batches (`Batch`), subjects (`Subject`), and faculty allocations.
- **Course Lab Record Templates:** Upload and manage per-programme Word (`.docx`) templates with Jinja2 placeholders, or download the starter sample template.
- **User Management & Bulk Import:** Add, edit, activate/deactivate, and monitor faculty and students (with detailed submission/review drawers), plus `.xlsx` / `.csv` bulk import with row-by-row validation preview.

### Faculty (`/portal/faculty/`)
- **Classroom Management:** Create classrooms (`name`, `course_code`, `programme`, `subject_name`, `batch`) with auto-generated unique join codes (`join_code`).
- **Student Enrollment:** Add existing students (search/select or by roll number/email), create new student accounts, remove students from a classroom, or bulk import students via `.xlsx` / `.csv` using the downloadable Excel template and validation preview.
- **Practical Builder:** Create drafts, preview student view, edit, and publish practicals with experiment numbers, 5 languages (`Python`, `Java`, `C`, `C++`, `JavaScript`), problem statements, constraints, sample I/O, starter code, expected code structure, execution limits, visible & hidden test cases, deadlines, max marks, and evaluation criteria.
- **Submission Review & Activity Monitoring:** Filter submissions, inspect source code and test results, view recorded student workspace activity timelines (paste/copy/cut/focus/shortcut events and review indicators), approve with marks/result, or request changes with feedback.

### Student (`/portal/student/`)
- **Assigned Classrooms Dashboard:** Displays only the classrooms to which the student has been assigned; classrooms added or removed by faculty reflect automatically.
- **Published Practicals & Workspace:** Search and filter practicals by completion and approval status, view problem details and visible sample tests, write code in the editor, run programs with custom `stdin` or against visible test cases, save versions, and submit for evaluation (evaluated against both visible and hidden test cases).
- **Activity & Paste Restrictions:** Restricted mode blocks external paste/drag-and-drop and records workspace activity metadata to the backend.
- **Approved-Only Lab Record Generation:** Preview and download lab records in **PDF** (with custom experiment selection and `pypdf` page range selection) or **Word (`.docx`)** (using the uploaded programme template or built-in layout). Unapproved practicals cannot be downloaded.

---

## Prerequisites

- **Python 3.12+** (a pre-configured virtual environment exists at `backend/venv/`)
- Optional for local code execution (`CODE_EXECUTOR=local`):
  - **Python** (built-in via `sys.executable`)
  - **Node.js** (`node`) for JavaScript
  - **JDK** (`javac` / `java`) for Java
  - **GCC / G++** (`gcc` / `g++`) for C / C++
- Production code execution supports **Judge0** (`CODE_EXECUTOR=judge0`).

---

## Quick Start (Windows / PowerShell)

1. Navigate to the `backend` directory:
   ```powershell
   cd backend
   ```

2. Activate the backend virtual environment (ensure no outer `venv` is active first):
   ```powershell
   .\venv\Scripts\Activate.ps1
   ```
   *(If setting up a fresh virtual environment from scratch:)*
   ```powershell
   python -m venv venv
   .\venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

3. Apply database migrations and seed demo data:
   ```powershell
   python manage.py migrate
   python manage.py seed_demo
   ```

4. Start the Django server:
   ```powershell
   python manage.py runserver 8000
   ```

5. Open **`http://127.0.0.1:8000/`** in your browser.

---

## Seeded Demo Accounts

| Role | Username | Password | Portal |
|---|---|---|---|
| **Admin** | `admin` | `admin123` | `/portal/admin/` |
| **Faculty** | `teacher` | `teacher123` | `/portal/faculty/` |
| **Student** | `student1` (also `student2`–`student10`) | `student123` | `/portal/student/` |

---

## Configuration (`backend/.env`)

Copy `backend/.env.example` to `backend/.env` to customize settings:

- `CODE_EXECUTOR`: `local` (development) or `judge0` (production)
- `JUDGE0_URL`, `JUDGE0_API_KEY`, `JUDGE0_RAPIDAPI_HOST`: Judge0 endpoint and credentials
- `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_HOST`, `POSTGRES_PORT`: PostgreSQL settings (uses SQLite `backend/db.sqlite3` when `POSTGRES_DB` is unset)
- `LABORA_SECURE_BROWSER_KEY`: Shared HMAC key for LABORA Secure Browser verification
- `AI_API_KEY`, `AI_BASE_URL`, `AI_MODEL`: Optional teacher-side submission summary AI integration

---

## Running Tests

From the `backend` directory (with `backend\venv` active):

```powershell
python manage.py test accounts labs -v 2
```

---

## Project Structure
## Project Structure

```text
labora/
│
├── accounts/                         # User management, authentication and roles
│   ├── migrations/
│   ├── admin.py
│   ├── apps.py
│   ├── excel_utils.py
│   ├── models.py
│   ├── permissions.py
│   ├── serializers.py
│   ├── tests.py
│   └── views.py
│
├── archive/
│   └── design/
│       └── completeDemo.html         # Archived UI design reference
│
├── labora/                           # Django project configuration
│   ├── __init__.py
│   ├── asgi.py
│   ├── settings.py
│   ├── urls.py
│   └── wsgi.py
│
├── labs/                             # Programming labs and practical management
│   ├── management/
│   │   └── commands/
│   │       └── seed_demo.py
│   ├── migrations/
│   ├── static/
│   │   └── labs/
│   │       ├── api.js
│   │       └── logo.png
│   ├── admin.py
│   ├── ai_review.py
│   ├── apps.py
│   ├── executor.py
│   ├── indicators.py
│   ├── models.py
│   ├── records.py
│   ├── section_records.py
│   ├── secure_browser.py
│   ├── serializers.py
│   ├── tests.py
│   └── views.py
│
├── media/                            # Uploaded programme record templates
│   └── templates/
│       └── programme/
│           ├── mca_tpl.docx
│           ├── mca_tpl_HfeNUtw.docx
│           └── mca_tpl_KGZnE9l.docx
│
├── static/                           # Root-level static assets
│   └── labs/
│
├── templates/                        # Django HTML templates
│   └── labs/
│       ├── activate.html
│       ├── admin_portal.html
│       ├── faculty_portal.html
│       ├── forgot_password.html
│       ├── login.html
│       ├── question_portal.html
│       ├── record.html
│       ├── reset_password.html
│       ├── section_questions.html
│       └── student_portal.html
│
├── .env.example                      # Environment configuration template
├── .gitignore                        # Git ignore rules
├── manage.py                         # Django management entry point
├── README.md                         # Project documentation
└── requirements.txt                  # Python dependencies
```

### Directory Descriptions

- **`accounts/`** – Handles authentication, user roles, programmes, departments, batches, subjects, and bulk user management.
- **`labs/`** – Handles classrooms, practicals, test cases, code execution, submissions, activity monitoring, and laboratory record generation.
- **`labora/`** – Contains Django project settings, URL routing, ASGI, and WSGI configuration.
- **`templates/`** – Contains Admin, Faculty, Student, login, activation, and password recovery HTML pages.
- **`static/`** – Contains root-level frontend static assets.
- **`media/`** – Stores uploaded programme-specific Word laboratory record templates.
- **`archive/`** – Contains archived design references.
- **`manage.py`** – Django command-line management entry point.
- **`requirements.txt`** – Python package dependencies.
- **`.env.example`** – Sample environment configuration.

    
