## LABORA – Programming Laboratory Management System

LABORA is a web-based programming laboratory management platform designed to simplify practical examination management, programming practice, faculty evaluation, and digital lab record generation.

The platform provides separate interfaces for Administrators, Faculty, and Students, connecting the complete programming laboratory workflow in one centralized system.

## 1. Key Features

### Admin Module

- Dashboard to monitor overall platform activities.
- Manage faculty, students, and users.
- View and monitor classrooms.
- Track practical submissions and approval activities.
- Monitor system statistics and activities.

### Faculty Module

- Create and manage classrooms independently.
- Add students individually or through Excel import.
- Search and manage classroom members.
- Create, edit, and publish programming practicals.
- Define problem statements, instructions, programming languages, and test cases.
- View and evaluate student submissions.
- Review source code and verification answers.
- Approve submissions or request corrections.
- Generate and download approved lab records.

### Student Module

- View enrolled classrooms and assigned practicals.
- Access programming practical questions.
- Write programs using an online coding workspace.
- Execute programs and view output or errors.
- Answer code-understanding verification questions.
- Submit practical work for faculty evaluation.
- Correct and resubmit programs when requested.
- View approved practicals.
- Download generated lab records.

## 2. Demo Login Credentials

Use the following credentials to access the different role-based dashboards in the current demo.

| Role    | Username  | Password     |
| ------- | --------- | ------------ |
| Admin   | `admin`   | `admin123`   |
| Faculty | `faculty` | `faculty123` |
| Student | `student` | `student123` |

**Note:** These are demonstration credentials intended for testing the application. They should be replaced with secure authentication credentials before production deployment.

## 3. Technology Stack

| Component       | Technology                     |
| --------------- | ------------------------------ |
| Frontend        | HTML, CSS, JavaScript          |
| Backend         | Python, Django                 |
| Database        | SQLite                         |
| Code Editor     | Monaco Editor                  |
| Code Execution  | Judge0 (integration-dependent) |
| Version Control | Git and GitHub                 |

## 4. Main Workflow

1. Users log in through the common login interface.
2. Users are redirected to their respective dashboards based on their roles.
3. Faculty creates classrooms and adds students.
4. Faculty creates and publishes programming practicals.
5. Students access assigned practicals and write their programs.
6. Students execute, verify, and submit their solutions.
7. Faculty reviews the submitted source code and verification responses.
8. Faculty approves the submission or requests corrections.
9. Students can correct and resubmit their work when required.
10. Approved practicals are included in the digital lab record.
11. Students and faculty can download the generated lab records.

## 5. User Roles

| Role          | Responsibility                                                      |
| ------------- | ------------------------------------------------------------------- |
| Administrator | Manages and monitors the overall platform.                          |
| Faculty       | Manages classrooms, practicals, submissions, and evaluations.       |
| Student       | Completes programming practicals and maintains digital lab records. |

## 6. Project Structure

```text
LABORA/
│
├── frontend/
│   ├── assets/
│   ├── components/
│   ├── pages/
│   │   ├── login/
│   │   ├── admin/
│   │   ├── faculty/
│   │   └── student/
│   ├── styles/
│   └── scripts/
│
├── backend/
│   ├── accounts/
│   ├── labora/
│   ├── manage.py
│   └── db.sqlite3
│
├── README.md
└── .gitignore
```

*The folder structure may vary depending on the current implementation.*

## 7. Installation and Setup

### Prerequisites

- Python 3.x
- pip
- Git
- A modern web browser

### Clone the Repository

```bash
git clone <repository-url>
cd labora
```

### Backend Setup

Navigate to the backend directory:

```bash
cd backend
```

Create a virtual environment:

```bash
python -m venv venv
```

Activate the virtual environment on Windows:

```bash
venv\Scripts\activate
```

Install dependencies:

```bash
pip install -r requirements.txt
```

Apply database migrations:

```bash
python manage.py migrate
```

Start the Django development server:

```bash
python manage.py runserver
```

The backend will be available at:

```text
http://127.0.0.1:8000/
```

### Frontend Setup

Open the frontend entry point in a browser or use a local development server, depending on the current frontend configuration.

## 8. Project Objective

The main objective of LABORA is to digitize and streamline programming laboratory activities by providing a centralized platform for practical assignment management, code evaluation, faculty approval, and automated lab record preparation.

It aims to reduce manual lab record preparation, improve the practical evaluation process, and provide an organized environment for students and faculty.

## 9. Future Enhancements

- Complete integration of online code execution.
- Automated lab record generation in PDF and Word formats.
- Enhanced submission tracking and evaluation.
- Advanced reporting and analytics.
- Improved security and authentication.
- Additional programming language support.

## 10. Project Status

**Status:** Under Development

LABORA is currently under development. Features and integrations are being implemented progressively.

---

**LABORA – Simplifying Programming Practicals and Digital Lab Records.**

