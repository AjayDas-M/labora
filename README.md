# LABORA

LABORA is a role-based programming laboratory management and automated lab record generation platform built with **Django 5**, **Django REST Framework**, **JWT authentication**, **PostgreSQL**, and integrated web portals for **Admin**, **Faculty**, and **Student** users.

---

## Key Features

### Admin Portal (`/portal/admin/`)
- **Institution Overview & Analytics:** Live PostgreSQL-backed KPI cards (`academic_year`, `batch`, and `semester` filters), Subject Overview table, department/batch reports (`/api/admin/reports/`), and recent platform activity timeline (`/api/admin/activity/`).
- **Academic Structure (Semester 1–10):** Manage programmes (`Department`), academic batches (`Batch` with Semester 1–10 dropdowns, validation, promotion, and student assignment guards), subjects (`Subject`), and faculty allocations (`SubjectMembership`).
- **Course Lab & Section Record Templates:** Upload, download, or replace `.docx` Jinja2 record/section templates and institution logos on `CollegeSettings` (with file-type/size/image verification), or download starter sample templates.
- **User Management & Bulk Import:** Create, edit, activate/deactivate, delete, and inspect faculty/student profiles (including submission and review drawers), resend activation invitations, and bulk import users via `.xlsx` / `.csv` with row-by-row validation preview.
- **Security & Governance:** Self-role-change and self-deactivation protection, case-insensitive duplicate guards, `pbkdf2_` password hashing, and audit logging via Django's `LogEntry`.

### Faculty Portal (`/portal/faculty/`) & Question Portal (`/question-portal/`)
- **Subject / Classroom Management:** View assigned subjects with join codes, manage student rosters (search/add existing students, create & invite students, remove students, or bulk import via Excel/CSV), and manage department record templates.
- **Practical Builder:** Create, preview, edit, and publish practicals across 5 languages (**C**, **C++**, **Java**, **Python**, **JavaScript**) with experiment numbers, problem statements, sample input, starter code, deadlines, and visible/hidden test cases (`PracticalTestCase`).
- **Submission Review & Integrity Monitoring:** Inspect student source code, execution outputs, test-case pass results, workspace activity indicators (copy/paste/cut/focus/shortcut events), approve submissions, request corrections, or generate optional AI review summaries.
- **Section Question Bank (`/question-portal/`):** Create and manage section-wise question banks per subject and export them as **PDF** or **Word (`.docx`)**.

### Student Portal (`/portal/student/`)
- **Enrolled Subjects & Practicals:** View assigned subjects (with semester details) and published practicals filtered by completion/approval status.
- **Interactive Coding Workspace:** Edit code with automatic version history (`CodeVersion`), run against custom `stdin` or visible test cases, record workspace integrity telemetry (`ActivityEvent`), and submit verified runs for review.
- **Approved-Only Lab Record Export:** Preview and download approved practical records as **PDF** (with experiment range & `pypdf` page-range slicing) or **Word (`.docx`)** rendered from Admin-configured templates or built-in layouts.

---

## Database Architecture (PostgreSQL)

Admin, Faculty, and Student modules share a single **PostgreSQL** database (`labora`) built around the approved **14-table ER diagram** (plus Django's standard auth junction tables):

- **`accounts` (6 domain tables):** `accounts_department`, `accounts_batch`, `accounts_user`, `accounts_subject`, `accounts_subject_membership`, `accounts_collegesettings`
- **`labs` (8 domain tables):** `labs_practical`, `labs_practicaltestcase`, `labs_submission`, `labs_codeversion`, `labs_execution`, `labs_activityevent`, `labs_questionsection`, `labs_sectionquestion`
- **Database Constraints:** PostgreSQL `CheckConstraint`s enforce `1 <= semester <= 10` on `Batch` and `Subject`, alongside case-insensitive / partial `UniqueConstraint`s on `Department` (`code`, `name`), `Batch` (`department`, `name`), `Subject` (`code`, `academic_year`), and `User` (`username`, non-empty `email`, student `roll_no`).

---

## Prerequisites

- **Python 3.12+** (local virtual environment at `.venv/`)
- **PostgreSQL 14+** (running and accessible via settings in `.env`)
- Optional for local code execution (`CODE_EXECUTOR=local` in development):
  - **Python** (`sys.executable`)
  - **Node.js** (`node`) for JavaScript and frontend script checks
  - **JDK** (`javac` / `java`) for Java
  - **GCC / G++** (`gcc` / `g++`) for C / C++
- Production code execution supports sandboxed **Judge0** (`CODE_EXECUTOR=judge0`).

---

## Quick Start

### 1. Configure Environment
Copy `.env.example` to `.env` at the repository root and set your PostgreSQL credentials (`POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_HOST`, `POSTGRES_PORT`) and `DJANGO_SECRET_KEY`.

Ensure the target PostgreSQL database exists (for example, `labora`).

### 2. Activate Virtual Environment & Install Dependencies

**macOS / Linux (`zsh` / `bash`):**
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

**Windows (PowerShell):**
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 3. Apply Migrations & Seed Demo Data
```bash
python manage.py migrate
python manage.py seed_demo
```

### 4. Start the Server
```bash
python manage.py runserver 127.0.0.1:8000
```

Open **`http://127.0.0.1:8000/`** in your browser.

---

## Seeded Demo Accounts

| Role | Username | Password | Portal |
|---|---|---|---|
| **Admin** | `admin` | `admin123` | `/portal/admin/` |
| **Faculty** | `teacher` | `teacher123` | `/portal/faculty/` |
| **Student** | `student1` (also `student2`–`student4`) | `student123` | `/portal/student/` |

---

## Environment Configuration (`.env`)

Key variables defined in `.env.example`:

- `DJANGO_SECRET_KEY`, `DJANGO_DEBUG`, `DJANGO_ALLOWED_HOSTS`, `CORS_ALLOWED_ORIGINS`, `TIME_ZONE`
- `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_CONN_MAX_AGE` *(PostgreSQL connection settings)*
- `CODE_EXECUTOR`: `judge0` (production) or `local` (development only)
- `JUDGE0_URL`, `JUDGE0_API_KEY`, `JUDGE0_RAPIDAPI_HOST`, `JUDGE0_LANG_C`, `JUDGE0_LANG_JAVA`, `JUDGE0_LANG_PYTHON`, `EXECUTION_TIMEOUT_SECONDS`, `RUN_RATE`
- `LABORA_SECURE_BROWSER_KEY`, `LABORA_SECURE_BROWSER_MAX_SKEW`
- `AI_API_KEY`, `AI_BASE_URL`, `AI_MODEL` *(optional OpenAI-compatible AI review summary)*
- `INDICATOR_LARGE_INSERT_CHARS`, `INDICATOR_LATE_CHANGE_MINUTES`, `INDICATOR_LATE_CHANGE_RATIO`
- `EMAIL_BACKEND`, `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_USE_TLS`, `LABORA_EMAIL_HOST_USER`, `LABORA_EMAIL_HOST_PASSWORD`, `DEFAULT_FROM_EMAIL`

---

## Running Checks & Tests

With `.venv` active (requires a running PostgreSQL instance for the test database):

```bash
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test accounts labs -v 2
```

---

## Project Structure

```text
labora-Devika/
│
├── accounts/                              # Auth, RBAC, Admin APIs, programmes, batches, subjects, users
│   ├── migrations/
│   │   ├── 0001_initial.py
│   │   ├── 0002_collegesettings_templates.py
│   │   ├── 0003_batch.py
│   │   ├── 0004_department_record_template_and_more.py
│   │   ├── 0005_user_activation_token_user_activation_token_expires_and_more.py
│   │   ├── 0006_remove_subject_students_remove_subject_teachers_and_more.py
│   │   ├── 0007_alter_user_batch.py
│   │   ├── 0008_align_erd.py
│   │   └── 0009_n03_constraints.py
│   ├── admin.py
│   ├── apps.py
│   ├── excel_utils.py                     # CSV/XLSX parser and import templates
│   ├── models.py                          # Department, Batch, User, SubjectMembership, Subject, CollegeSettings
│   ├── permissions.py                     # Role & active-account DRF permissions
│   ├── serializers.py
│   ├── tests.py
│   └── views.py
│
├── archive/
│   └── design/
│       └── completeDemo.html              # Archived UI reference
│
├── labora/                                # Django project configuration
│   ├── asgi.py
│   ├── settings.py                        # PostgreSQL, JWT, static/media, executor & mail settings
│   ├── urls.py                            # API + portal routes
│   └── wsgi.py
│
├── labs/                                  # Practicals, workspace execution, reviews, reports & record export
│   ├── management/
│   │   └── commands/
│   │       └── seed_demo.py
│   ├── migrations/
│   │   ├── 0001_initial.py
│   │   ├── 0002_questionsection_sectionquestion.py
│   │   ├── 0003_practicaltestcase_alter_practical_options_and_more.py
│   │   ├── 0004_remove_classroom_students_remove_classroom_teachers_and_more.py
│   │   └── 0005_align_erd.py
│   ├── admin.py
│   ├── ai_review.py
│   ├── apps.py
│   ├── executor.py
│   ├── indicators.py
│   ├── models.py                          # Practical, PracticalTestCase, Submission, CodeVersion, ActivityEvent, Execution, QuestionSection, SectionQuestion
│   ├── records.py                         # Lab record PDF/DOCX builder
│   ├── section_records.py                 # Question section PDF/DOCX builder
│   ├── secure_browser.py
│   ├── serializers.py
│   ├── tests.py
│   └── views.py
│
├── media/                                 # Uploaded logos and DOCX templates
│
├── static/
│   └── labs/
│       ├── api.js                         # Shared JWT auth, API client & UI helpers
│       └── logo.png
│
├── templates/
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
├── .env.example
├── .gitignore
├── manage.py
├── README.md
└── requirements.txt
```
