"""
Program execution.

Production: Judge0 (self-hosted or RapidAPI). Untrusted student code never runs
on the LABORA server.

Development: CODE_EXECUTOR=local runs code with a timeout in a temp directory on
this machine. It is NOT a sandbox - use it only on a developer laptop.
"""
import base64
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass

import requests
from django.conf import settings


@dataclass
class RunResult:
    status: str
    stdout: str = ""
    stderr: str = ""
    compile_output: str = ""
    time: str = ""
    memory: int | None = None


class ExecutorError(Exception):
    pass


def _b64(s: str) -> str:
    return base64.b64encode((s or "").encode()).decode()


def _unb64(s):
    if not s:
        return ""
    return base64.b64decode(s).decode(errors="replace")


def normalize_language(lang: str) -> str:
    m = {
        "c": "c",
        "c++": "cpp",
        "cpp": "cpp",
        "java": "java",
        "python": "python",
        "py": "python",
        "javascript": "javascript",
        "js": "javascript",
    }
    return m.get((lang or "").strip().lower(), (lang or "").strip().lower())


def run_judge0(language: str, code: str, stdin: str, time_limit: float | None = None) -> RunResult:
    lang = normalize_language(language)
    lang_id = settings.JUDGE0_LANGUAGE_IDS[lang]
    headers = {"Content-Type": "application/json"}
    if settings.JUDGE0_RAPIDAPI_HOST:
        headers["X-RapidAPI-Key"] = settings.JUDGE0_API_KEY
        headers["X-RapidAPI-Host"] = settings.JUDGE0_RAPIDAPI_HOST
    elif settings.JUDGE0_API_KEY:
        headers["X-Auth-Token"] = settings.JUDGE0_API_KEY
    timeout_val = float(time_limit or settings.EXECUTION_TIMEOUT_SECONDS)
    payload = {
        "language_id": lang_id,
        "source_code": _b64(code),
        "stdin": _b64(stdin),
        "cpu_time_limit": min(max(timeout_val, 0.5), 15.0),
    }
    url = settings.JUDGE0_URL.rstrip("/") + "/submissions?base64_encoded=true&wait=true"
    try:
        resp = requests.post(url, json=payload, headers=headers, timeout=60)
    except requests.RequestException as exc:
        raise ExecutorError(f"Could not reach Judge0 at {settings.JUDGE0_URL}: {exc}") from exc
    if resp.status_code >= 400:
        raise ExecutorError(f"Judge0 returned HTTP {resp.status_code}: {resp.text[:300]}")
    data = resp.json()
    return RunResult(
        status=(data.get("status") or {}).get("description", "Unknown"),
        stdout=_unb64(data.get("stdout")),
        stderr=_unb64(data.get("stderr")),
        compile_output=_unb64(data.get("compile_output")),
        time=str(data.get("time") or ""),
        memory=data.get("memory"),
    )


def _proc(cmd, cwd, stdin, timeout):
    return subprocess.run(cmd, cwd=cwd, input=stdin, capture_output=True, text=True, timeout=timeout)


def run_local(language: str, code: str, stdin: str, time_limit: float | None = None) -> RunResult:
    """DEVELOPMENT ONLY. Mirrors Judge0 status names."""
    lang = normalize_language(language)
    timeout = min(float(time_limit or settings.EXECUTION_TIMEOUT_SECONDS), 15.0)
    work = tempfile.mkdtemp(prefix="labora-run-")
    try:
        if lang == "python":
            path = os.path.join(work, "main.py")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(code)
            run_cmd = [sys.executable, "-I", path]
        elif lang == "javascript":
            path = os.path.join(work, "main.js")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(code)
            if not shutil.which("node"):
                raise ExecutorError("node is not installed on this server (needed for JavaScript in local mode).")
            run_cmd = ["node", path]
        elif lang == "c":
            src = os.path.join(work, "main.c")
            with open(src, "w", encoding="utf-8") as fh:
                fh.write(code)
            exe = os.path.join(work, "main.exe" if os.name == "nt" else "main")
            try:
                comp = _proc(["gcc", src, "-o", exe, "-lm"], work, "", 30)
            except FileNotFoundError:
                raise ExecutorError("gcc is not installed on this server (needed for C in local mode).")
            except subprocess.TimeoutExpired:
                return RunResult(status="Compilation Error", compile_output="C compilation timed out.")
            if comp.returncode != 0:
                return RunResult(status="Compilation Error", compile_output=comp.stderr)
            run_cmd = [exe]
        elif lang == "cpp":
            src = os.path.join(work, "main.cpp")
            with open(src, "w", encoding="utf-8") as fh:
                fh.write(code)
            exe = os.path.join(work, "main.exe" if os.name == "nt" else "main")
            try:
                comp = _proc(["g++", src, "-o", exe], work, "", 30)
            except FileNotFoundError:
                raise ExecutorError("g++ is not installed on this server (needed for C++ in local mode).")
            except subprocess.TimeoutExpired:
                return RunResult(status="Compilation Error", compile_output="C++ compilation timed out.")
            if comp.returncode != 0:
                return RunResult(status="Compilation Error", compile_output=comp.stderr)
            run_cmd = [exe]
        elif lang == "java":
            src = os.path.join(work, "Main.java")
            with open(src, "w", encoding="utf-8") as fh:
                fh.write(code)
            try:
                comp = _proc(["javac", src], work, "", 30)
            except FileNotFoundError:
                raise ExecutorError("javac (JDK) is not installed on this server (needed for Java in local mode).")
            except subprocess.TimeoutExpired:
                return RunResult(status="Compilation Error", compile_output="Java compilation timed out.")
            if comp.returncode != 0:
                return RunResult(status="Compilation Error", compile_output=comp.stderr)
            run_cmd = ["java", "-cp", work, "Main"]
        else:
            raise ExecutorError(f"Unsupported language {language}")
        try:
            p = _proc(run_cmd, work, stdin, timeout)
        except subprocess.TimeoutExpired as exc:
            out = exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            return RunResult(status="Time Limit Exceeded", stdout=out)
        st = "Accepted" if p.returncode == 0 else "Runtime Error (NZEC)"
        return RunResult(status=st, stdout=p.stdout, stderr=p.stderr)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def run_code(language: str, code: str, stdin: str = "", time_limit: float | None = None) -> RunResult:
    if settings.CODE_EXECUTOR == "local":
        return run_local(language, code, stdin, time_limit=time_limit)
    return run_judge0(language, code, stdin, time_limit=time_limit)


def compare_output(actual: str, expected: str, mode: str = "trim") -> bool:
    a = (actual or "").replace("\r\n", "\n")
    e = (expected or "").replace("\r\n", "\n")
    if mode == "exact":
        return a == e
    # default "trim": strip trailing whitespace per line and leading/trailing blank lines
    a_lines = [ln.rstrip() for ln in a.strip().split("\n")]
    e_lines = [ln.rstrip() for ln in e.strip().split("\n")]
    return a_lines == e_lines


def evaluate_test_cases(practical, code: str, include_hidden: bool = False, redact_hidden: bool = True):
    """Run practical test cases against `code` using Judge0/local execution engine."""
    qs = practical.test_cases.filter(is_active=True).order_by("test_case_no", "id")
    if not include_hidden:
        qs = qs.filter(is_hidden=False)
    tcs = list(qs)
    if not tcs:
        return {"total": 0, "passed": 0, "all_passed": True, "results": [], "last_accepted_res": None}

    results = []
    passed = 0
    last_accepted_res = None
    last_accepted_stdin = ""
    timeout_val = getattr(practical, "time_limit", None) or settings.EXECUTION_TIMEOUT_SECONDS
    cmp_mode = getattr(practical, "comparison_mode", "trim")
    for tc in tcs:
        res = run_code(practical.language, code, tc.input_data or "", time_limit=timeout_val)
        ok = res.status == "Accepted" and compare_output(res.stdout, tc.expected_output, cmp_mode)
        if ok:
            passed += 1
        if res.status == "Accepted" and last_accepted_res is None:
            last_accepted_res = res
            last_accepted_stdin = tc.input_data or ""
        entry = {
            "id": tc.id,
            "test_case_no": tc.test_case_no,
            "order": tc.test_case_no,
            "is_hidden": tc.is_hidden,
            "passed": ok,
            "status": res.status if res.status != "Accepted" or ok else "Wrong Answer",
            "_raw": res,
            "_stdin": tc.input_data or "",
        }
        if not tc.is_hidden or not redact_hidden:
            entry["input"] = tc.input_data
            entry["expected_output"] = tc.expected_output
            entry["actual_output"] = res.stdout
            entry["stderr"] = res.stderr
            entry["compile_output"] = res.compile_output
        results.append(entry)

    return {
        "total": len(tcs),
        "passed": passed,
        "all_passed": passed == len(tcs),
        "results": results,
        "last_accepted_res": last_accepted_res,
        "last_accepted_stdin": last_accepted_stdin,
    }
