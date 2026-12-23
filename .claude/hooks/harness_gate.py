#!/usr/bin/env python3
"""Claude Code Harness gate: pre-bash / post-edit / stop / full / security.

由 .claude/settings.json 的 hooks 调用；设计规则见 .claude/rules/。
- post-edit: PostToolUse 快速门禁（单文件语法/lint/安全策略/依赖清单 SCA）
- stop: Stop hook 交付门禁（changed-lines 过滤的 ruff/mypy/bandit + tsc + oxlint + AC/测试约束 + 测试运行）
- full: /quality-gate 手动全量（同 stop 但不受 stop_hook_active 短路）
- security: /security-scan SAST + secrets + SCA
退出码：0 通过；2 阻断（stderr 返回给 Claude）；1 脚本自身错误。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path(__file__).resolve().parents[2]).resolve()
MAX_OUT = 12000

SECRET_PATTERNS = [
    (re.compile(r"sk-[A-Za-z0-9_-]{20,}"), "疑似 OpenAI/Anthropic/Langfuse secret key"),
    (re.compile(r"sk-lf-[A-Za-z0-9_-]{10,}"), "疑似 Langfuse secret key"),
    (re.compile(r"pk-lf-[A-Za-z0-9_-]{10,}"), "疑似 Langfuse public key"),
    (re.compile(r"tvly-[A-Za-z0-9_-]{10,}"), "疑似 Tavily API key"),
    (re.compile(r"ragflow-[A-Za-z0-9_-]{10,}"), "疑似 RAGFlow API key"),
    (re.compile(r"mkt_[A-Za-z0-9_-]{16,}"), "疑似东方财富 API key"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "疑似 AWS Access Key"),
    (re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"), "私钥内容"),
    (re.compile(r"(?i)(?:api[_-]?key|secret|password|token)\s*[:=]\s*['\"][A-Za-z0-9_\-]{20,}['\"]"), "疑似硬编码凭据"),
]
SECRET_ALLOW = re.compile(r"(?i)(example|placeholder|redacted|dummy|fake|test|your[_-]|xxx|\*\*\*|\.\.\.|<|\$\{|\bos\.environ\b|getenv|process\.env|settings\.)")
DANGEROUS_LINE_PATTERNS = [
    (re.compile(r"\bshell\s*=\s*True\b"), "禁止 shell=True（命令注入风险；使用参数列表）"),
    (re.compile(r"\bos\.system\s*\("), "禁止 os.system"),
    (re.compile(r"\bpickle\.loads?\s*\("), "禁止 pickle 反序列化不可信数据"),
    (re.compile(r"\byaml\.load\s*\((?![^\n]*(?:SafeLoader|safe_load))"), "yaml.load 必须使用 SafeLoader"),
    (re.compile(r"\bverify\s*=\s*False\b"), "禁止关闭 TLS 校验 verify=False"),
    (re.compile(r"dangerouslySetInnerHTML"), "禁止 dangerouslySetInnerHTML"),
    (re.compile(r"\.innerHTML\s*="), "禁止直接写 innerHTML"),
    (re.compile(r"\bnew Function\s*\("), "禁止 new Function"),
    (re.compile(r"(?<![A-Za-z_])eval\s*\("), "禁止 eval("),
    (re.compile(r"(?<![A-Za-z_])exec\s*\("), "禁止 exec("),
]
CODE_EXTS = {".py", ".ts", ".tsx", ".js", ".jsx", ".sh", ".bash", ".yml", ".yaml"}
HARNESS_APPS = {"parlant-agent-runtime", "parlant-agent-server", "parlant-agent-web"}
SKIP_DIRS = {"node_modules", ".venv", "dist", "parlant-data", ".git", "__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache"}
TEST_PATTERNS = [
    re.compile(r"(^|/)tests?/(?:.*/)?test_[^/]+\.py$"),
    re.compile(r"(^|/)test_[^/]+\.py$"),
    re.compile(r"_test\.py$"),
    re.compile(r"\.(test|spec)\.(ts|tsx|js|jsx)$"),
    re.compile(r"(^|/)__tests__/.*\.(test|spec)\.(ts|tsx|js|jsx)$"),
]


def out(msg: str, *, stream=sys.stderr) -> None:
    print(msg[:MAX_OUT], file=stream)


def read_hook_input() -> dict:
    try:
        if sys.stdin.isatty():
            return {}
        raw = sys.stdin.read()
        if not raw.strip():
            return {}
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def run(cmd: list[str], cwd: Path | None = None, timeout: int = 120) -> tuple[int, str, str]:
    try:
        cp = subprocess.run(
            cmd, cwd=str(cwd or ROOT), capture_output=True, text=True, timeout=timeout
        )
        return cp.returncode, cp.stdout, cp.stderr
    except subprocess.TimeoutExpired:
        return 124, "", f"命令超时（{timeout}s）：{' '.join(cmd)}"
    except FileNotFoundError:
        return 127, "", f"命令不存在：{cmd[0]}"
    except Exception as exc:  # noqa: BLE001
        return 1, "", f"执行失败：{cmd[0]}: {exc}"


def git(*args: str, timeout: int = 30) -> tuple[int, str, str]:
    return run(["git", *args], timeout=timeout)


def relpath(path: str | Path) -> str | None:
    try:
        p = Path(path)
        if not p.is_absolute():
            p = (ROOT / p)
        return p.resolve().relative_to(ROOT).as_posix()
    except Exception:
        return None


def is_skipped(rel: str) -> bool:
    return any(part in SKIP_DIRS for part in Path(rel).parts)


def changed_files(include_untracked: bool = True) -> list[str]:
    files: set[str] = set()
    rc, so, _ = git("diff", "--name-only", "HEAD")
    if rc == 0:
        files.update(x.strip() for x in so.splitlines() if x.strip())
    else:
        rc, so, _ = git("status", "--porcelain")
        for line in so.splitlines():
            if len(line) > 3:
                files.add(line[3:].split(" -> ")[-1].strip())
    if include_untracked:
        rc, so, _ = git("ls-files", "--others", "--exclude-standard")
        if rc == 0:
            files.update(x.strip() for x in so.splitlines() if x.strip())
    out_files = []
    for f in sorted(files):
        if (ROOT / f).exists() and not is_skipped(f):
            out_files.append(f)
    return out_files


def is_untracked(rel: str) -> bool:
    rc, so, _ = git("ls-files", "--others", "--exclude-standard", "--", rel)
    return rc == 0 and bool(so.strip())


def changed_line_ranges(rel: str) -> list[tuple[int, int]] | None:
    """返回新增/修改行号区间；untracked 文件返回 None（全部行都算改动）。"""
    if is_untracked(rel):
        return None
    rc, so, _ = git("diff", "-U0", "HEAD", "--", rel)
    if rc != 0:
        return None
    ranges: list[tuple[int, int]] = []
    for line in so.splitlines():
        m = re.match(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", line)
        if not m:
            continue
        start = int(m.group(1))
        count = int(m.group(2) or "1")
        if count > 0:
            ranges.append((start, start + count - 1))
    return ranges


def line_changed(line: int | None, ranges: list[tuple[int, int]] | None) -> bool:
    if ranges is None:
        return True
    if not line:
        return True
    return any(a <= line <= b for a, b in ranges)


def app_dir(rel: str) -> str:
    return rel.split("/", 1)[0]


def app_venv_tool(rel: str, tool: str) -> str | None:
    app = app_dir(rel)
    cand = ROOT / app / ".venv" / "bin" / tool
    if cand.exists():
        return str(cand)
    return shutil.which(tool)


def scan_file_policy(rel: str, *, only_changed_lines: bool = True) -> list[str]:
    """高置信度 SAST/秘密/项目边界规则扫描（只报改动行以减少历史噪音）。"""
    if rel.startswith(".claude/"):
        return []  # harness 自身（含检测规则文本）不参与策略自扫描
    path = ROOT / rel
    if not path.is_file():
        return []
    ext = path.suffix
    if ext not in CODE_EXTS and not rel.endswith(".env"):
        return []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return []
    ranges = changed_line_ranges(rel) if only_changed_lines else None
    findings: list[str] = []
    in_comment_block = False
    for i, line in enumerate(text.splitlines(), 1):
        if not line_changed(i, ranges):
            continue
        stripped = line.strip()
        # 跳过纯注释行（但私钥标记/secret 仍然检查）
        if ext in {".py", ".ts", ".tsx", ".js", ".jsx", ".sh", ".bash"} and (
            stripped.startswith(("#", "//", "*", "/*")) and "BEGIN" not in line
        ):
            continue
        for pat, desc in SECRET_PATTERNS:
            if pat.search(line) and not SECRET_ALLOW.search(line):
                findings.append(f"{rel}:{i}: {desc}（密钥/凭据不得入库；使用 .env）")
        if ext in {".py", ".ts", ".tsx", ".js", ".jsx", ".sh", ".bash"}:
            for pat, desc in DANGEROUS_LINE_PATTERNS:
                if pat.search(line):
                    findings.append(f"{rel}:{i}: {desc}")
    # Python AST 检查：httpx 客户端必须 timeout；本机地址必须 trust_env=False
    if ext == ".py":
        findings.extend(_scan_python_ast(rel, text, ranges))
    return findings


def _scan_python_ast(rel: str, text: str, ranges: list[tuple[int, int]] | None) -> list[str]:
    import ast

    findings: list[str] = []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return findings  # py_compile 会报
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = ""
        if isinstance(func, ast.Attribute):
            name = func.attr
        elif isinstance(func, ast.Name):
            name = func.id
        is_httpx = False
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id == "httpx":
            is_httpx = True
        is_requests = isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id == "requests"
        if name in {"AsyncClient", "Client"} and is_httpx:
            if not line_changed(getattr(node, "lineno", None), ranges):
                continue
            kw = {k.arg: k.value for k in node.keywords if k.arg}
            if "timeout" not in kw:
                findings.append(f"{rel}:{node.lineno}: httpx Client 调用必须显式设置 timeout=")
            # 本机地址必须 trust_env=False
            consts = [n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
            if any(("127.0.0.1" in s or "localhost" in s) for s in consts):
                te = kw.get("trust_env")
                if not (isinstance(te, ast.Constant) and te.value is False):
                    findings.append(f"{rel}:{node.lineno}: 访问本机地址的 httpx Client 必须 trust_env=False")
        if is_requests and name in {"get", "post", "put", "delete", "patch", "request"}:
            if not line_changed(getattr(node, "lineno", None), ranges):
                continue
            kw = {k.arg for k in node.keywords}
            if "timeout" not in kw:
                # 多行调用可能 timeout 在别处；仅在单行调用上强制
                if getattr(node, "end_lineno", node.lineno) == node.lineno:
                    findings.append(f"{rel}:{node.lineno}: requests 调用必须显式设置 timeout=")
    return findings


def check_blocked_files(files: list[str]) -> list[str]:
    findings: list[str] = []
    rc, staged, _ = git("diff", "--cached", "--name-only")
    staged_files = staged.splitlines() if rc == 0 else []
    for rel in sorted(set(files) | set(staged_files)):
        base = Path(rel).name
        if base == ".env" or (base.startswith(".env.") and base != ".env.example"):
            findings.append(f"{rel}: 禁止提交 .env 环境变量文件")
        if base.endswith((".pem", ".key", ".p12")):
            findings.append(f"{rel}: 禁止提交密钥/证书文件")
    return findings


def run_ruff(files: list[str], *, only_changed: bool = True) -> list[str]:
    py_files = [f for f in files if f.endswith(".py") and app_dir(f) in HARNESS_APPS]
    if not py_files:
        return []
    findings: list[str] = []
    by_app: dict[str, list[str]] = {}
    for f in py_files:
        by_app.setdefault(app_dir(f), []).append(f)
    for app, fs in by_app.items():
        ruff = app_venv_tool(fs[0], "ruff")
        if not ruff:
            findings.append(f"[{app}] 未安装 ruff（运行 `cd {app} && uv sync`）——跳过 lint")
            continue
        rel_fs = [str(Path(f).relative_to(app)) for f in fs]
        rc, so, se = run([ruff, "check", "--output-format", "json", *rel_fs], cwd=ROOT / app, timeout=60)
        if rc == 127:
            findings.append(f"[{app}] ruff 执行失败：{se}")
            continue
        try:
            data = json.loads(so or "[]")
        except Exception:
            data = []
        for item in data:
            fname = item.get("filename") or ""
            full = (ROOT / app / fname).resolve() if not Path(fname).is_absolute() else Path(fname).resolve()
            try:
                rel = full.relative_to(ROOT).as_posix()
            except Exception:
                rel = fname
            row = (item.get("location") or {}).get("row")
            if only_changed and not line_changed(row, changed_line_ranges(rel) if (ROOT / rel).exists() else None):
                continue
            code = item.get("code", "?")
            msg = item.get("message", "")
            findings.append(f"{rel}:{row}: [{code}] {msg}")
        if rc not in (0, 1) and not data:
            # ruff config/执行错误
            findings.append(f"[{app}] ruff 执行错误（rc={rc}）：{se.strip()[:300]}")
    return findings


def run_mypy(files: list[str]) -> list[str]:
    py_files = [f for f in files if f.endswith(".py") and app_dir(f) in HARNESS_APPS]
    if not py_files:
        return []
    findings: list[str] = []
    by_app: dict[str, list[str]] = {}
    for f in py_files:
        by_app.setdefault(app_dir(f), []).append(f)
    for app, fs in by_app.items():
        mypy = app_venv_tool(fs[0], "mypy")
        if not mypy:
            findings.append(f"[{app}] 未安装 mypy（运行 `cd {app} && uv sync`）——跳过类型检查")
            continue
        rel_fs = [str(Path(f).relative_to(app)) for f in fs]
        with __import__("tempfile").TemporaryDirectory(prefix="mypy_cache_") as cache:
            rc, so, se = run(
                [
                    mypy, "--ignore-missing-imports", "--follow-imports=silent",
                    "--no-error-summary", "--show-error-codes", "--cache-dir", cache, *rel_fs,
                ],
                cwd=ROOT / app, timeout=120,
            )
        for line in (so + "\n" + se).splitlines():
            m = re.match(r"^([^:]+):(\d+): error: (.*)$", line.strip())
            if not m:
                continue
            fname, ln, msg = m.group(1), int(m.group(2)), m.group(3)
            rel = (Path(app) / fname).as_posix()
            if (ROOT / rel).exists() and not line_changed(ln, changed_line_ranges(rel)):
                continue
            findings.append(f"{rel}:{ln}: [mypy] {msg}")
    return findings


def run_bandit(files: list[str]) -> tuple[list[str], list[str]]:
    """返回 (blocking, warnings)：只看改动行的 MEDIUM/HIGH。"""
    py_files = [f for f in files if f.endswith(".py") and app_dir(f) in HARNESS_APPS]
    if not py_files:
        return [], []
    blocking: list[str] = []
    warnings: list[str] = []
    by_app: dict[str, list[str]] = {}
    for f in py_files:
        by_app.setdefault(app_dir(f), []).append(f)
    for app, fs in by_app.items():
        bandit = app_venv_tool(fs[0], "bandit")
        if not bandit:
            warnings.append(f"[{app}] 未安装 bandit —— 跳过 SAST（运行 `uv sync`）")
            continue
        rc, so, se = run([bandit, "-q", "-f", "json", *fs], cwd=ROOT, timeout=90)
        try:
            data = json.loads(so or "{}")
        except Exception:
            if rc not in (0, 1):
                warnings.append(f"[{app}] bandit 执行失败：{se[:200]}")
            continue
        for r in data.get("results", []) or []:
            fname = r.get("filename") or ""
            rel = relpath(fname) or fname
            ln = r.get("line_number")
            if (ROOT / rel).exists() and not line_changed(ln, changed_line_ranges(rel)):
                continue
            sev = str(r.get("issue_severity", "")).upper()
            if is_test_file(rel) and r.get("test_id") == "B101":
                continue  # pytest 测试用 assert 是惯用法，不报 B101
            msg = f"{rel}:{ln}: [bandit {r.get('test_id')} {sev}] {r.get('issue_text')}"
            if sev in {"HIGH", "MEDIUM"}:
                blocking.append(msg)
            else:
                warnings.append(msg)
    return blocking, warnings


def _pytest_files(app: str) -> list[Path]:
    base = ROOT / app
    if not base.exists():
        return []
    found = []
    for dname in ("tests", "test"):
        d = base / dname
        if d.is_dir():
            found.extend(p for p in d.rglob("test_*.py"))
            found.extend(p for p in d.rglob("*_test.py"))
    return found


def is_test_file(rel: str) -> bool:
    return any(p.search(rel) for p in TEST_PATTERNS)


def check_test_and_ac_policy(files: list[str]) -> list[str]:
    findings: list[str] = []
    app_code: set[str] = set()
    app_tests: set[str] = set()
    test_files: list[str] = []
    for rel in files:
        parts = Path(rel).parts
        app = parts[0] if parts else ""
        if app not in {"parlant-agent-runtime", "parlant-agent-server", "parlant-agent-web"}:
            continue
        if is_test_file(rel):
            app_tests.add(app)
            test_files.append(rel)
            continue
        if app in {"parlant-agent-runtime", "parlant-agent-server"} and len(parts) > 1 and parts[1] == "app":
            app_code.add(app)
        elif app == "parlant-agent-web" and len(parts) > 2 and parts[1] == "src":
            # 测试夹具/样式文件不强制测试
            if rel.startswith("parlant-agent-web/src/test/"):
                continue
            if Path(rel).suffix in {".ts", ".tsx"}:
                app_code.add(app)
    if not os.environ.get("HARNESS_SKIP_TEST_PRESENCE"):
        for app in sorted(app_code - app_tests):
            findings.append(
                f"[{app}] 修改了生产代码但未新增/更新同子应用测试文件——"
                "请按 .claude/rules/testing.md 为验收标准（AC-xxx）补充可执行测试"
            )
    if not os.environ.get("HARNESS_SKIP_AC_GATE") and test_files:
        has_ac = False
        for rel in test_files:
            try:
                text = (ROOT / rel).read_text(encoding="utf-8", errors="replace")
                added = text
                # 对 tracked 文件只检查新增/修改行
                ranges = changed_line_ranges(rel)
                if ranges is not None:
                    lines = text.splitlines()
                    added = "\n".join(lines[i - 1] for a, b in ranges for i in range(a, min(b, len(lines)) + 1))
                if re.search(r"AC[-_][A-Za-z0-9]+[-_]\d+", added):
                    has_ac = True
                    break
            except Exception:
                continue
        if not has_ac:
            findings.append(
                "[tests] 新增/修改的测试文件缺少验收标准编号（如 AC-SKILL-01）——"
                "测试必须基于 EARS 验收标准（.claude/rules/testing.md）"
            )
    return findings


def run_tests(files: list[str]) -> list[str]:
    findings: list[str] = []
    for app in ("parlant-agent-runtime", "parlant-agent-server"):
        changed_tests = [f for f in files if app_dir(f) == app and is_test_file(f)]
        existing = _pytest_files(app)
        if not changed_tests and not (existing and any(app_dir(f) == app and "/app/" in f for f in files)):
            continue
        pytest = ROOT / app / ".venv" / "bin" / "pytest"
        if not pytest.exists():
            findings.append(f"[{app}] 未安装 pytest（运行 `cd {app} && uv sync`）")
            continue
        rc, so, se = run([str(pytest), "-q"], cwd=ROOT / app, timeout=180)
        if rc != 0:
            findings.append(f"[{app}] pytest 失败：\n{(so + se).strip()[-1500:]}")
    web_changed = [f for f in files if app_dir(f) == "parlant-agent-web" and is_test_file(f)]
    web_existing = []
    for pat in ("*.test.ts", "*.test.tsx", "*.spec.ts", "*.spec.tsx"):
        web_existing.extend((ROOT / "parlant-agent-web" / "src").rglob(pat))
    if (web_changed or web_existing) and any(app_dir(f) == "parlant-agent-web" and f.startswith("parlant-agent-web/src/") for f in files):
        vitest = ROOT / "parlant-agent-web" / "node_modules" / ".bin" / "vitest"
        if not vitest.exists():
            findings.append("[parlant-agent-web] 未安装 vitest（运行 `npm install`）")
        else:
            rc, so, se = run([str(vitest), "run", "--passWithNoTests"], cwd=ROOT / "parlant-agent-web", timeout=180)
            if rc != 0:
                findings.append(f"[parlant-agent-web] vitest 失败：\n{(so + se).strip()[-1500:]}")
    return findings


def run_tsc() -> list[str]:
    web = ROOT / "parlant-agent-web"
    tsc = web / "node_modules" / ".bin" / "tsc"
    if not tsc.exists():
        return ["[parlant-agent-web] 缺少 node_modules/.bin/tsc（运行 `npm install`）"]
    rc, so, se = run([str(tsc), "-b", "--pretty", "false"], cwd=web, timeout=120)
    if rc != 0:
        return [f"[parlant-agent-web] tsc -b 失败：\n{(so + se).strip()[-2500:]}"]
    return []


def run_oxlint(files: list[str]) -> list[str]:
    web_files = [f for f in files if app_dir(f) == "parlant-agent-web" and Path(f).suffix in {".ts", ".tsx", ".js", ".jsx"}]
    if not web_files:
        return []
    oxlint = ROOT / "parlant-agent-web" / "node_modules" / ".bin" / "oxlint"
    if not oxlint.exists():
        return ["[parlant-agent-web] 未安装 oxlint（运行 `npm install`）"]
    rels = [str(Path(f).relative_to("parlant-agent-web")) for f in web_files]
    rc, so, se = run([str(oxlint), "--format", "json", *rels], cwd=ROOT / "parlant-agent-web", timeout=60)
    findings: list[str] = []
    try:
        data = json.loads(so or "{}")
    except Exception:
        data = None
    if isinstance(data, dict) and isinstance(data.get("diagnostics"), list):
        for d in data["diagnostics"]:
            rel = relpath(d.get("filename") or "") or (d.get("filename") or "")
            labels = d.get("labels") or []
            line = None
            if labels:
                line = (labels[0].get("span") or {}).get("line")
            if not line_changed(line, changed_line_ranges(rel) if (ROOT / rel).exists() else None):
                continue
            sev = str(d.get("severity", "warning"))
            code = d.get("code") or "?"
            msg = d.get("message") or ""
            findings.append(f"{rel}:{line}: [oxlint {sev} {code}] {msg}")
        if rc not in (0, 1) and not findings:
            findings.append(f"[parlant-agent-web] oxlint 执行错误（rc={rc}）：{se.strip()[:300]}")
        return findings
    if rc != 0:
        return [f"[parlant-agent-web] oxlint 失败：\n{(so + se).strip()[-2000:]}"]
    return []


def run_sca_npm() -> list[str]:
    web = ROOT / "parlant-agent-web"
    if not (web / "package.json").exists():
        return []
    rc, so, se = run(["npm", "audit", "--omit=dev", "--audit-level=high"], cwd=web, timeout=60)
    if rc not in (0, 1):
        return [f"[SCA web] npm audit 执行失败：{se.strip()[:300]}"]
    if rc == 1:
        return [f"[SCA web] npm audit 发现高危依赖漏洞：\n{(so + se).strip()[-1500:]}"]
    return []


def run_sca_python(app: str) -> list[str]:
    base = ROOT / app
    audit = base / ".venv" / "bin" / "pip-audit"
    if not audit.exists():
        return [f"[SCA {app}] 未安装 pip-audit（运行 `cd {app} && uv sync`）"]
    rc, so, se = run([str(audit), "--local", "--skip-editable"], cwd=base, timeout=150)
    if rc != 0:
        tail = (so + se).strip()[-2000:]
        return [f"[SCA {app}] pip-audit 发现依赖漏洞：\n{tail}"]
    return []


def post_edit_main() -> int:
    data = read_hook_input()
    tool_input = data.get("tool_input") or {}
    fp = tool_input.get("file_path") or tool_input.get("path") or ""
    rel = relpath(fp) if fp else None
    if not rel or is_skipped(rel):
        return 0
    findings: list[str] = []
    if Path(rel).suffix == ".py":
        app = app_dir(rel)
        py = ROOT / app / ".venv" / "bin" / "python"
        rc, so, se = run([str(py) if py.exists() else sys.executable, "-m", "py_compile", str(ROOT / rel)], timeout=30)
        if rc != 0:
            findings.append(f"{rel}: Python 语法错误：\n{(so + se).strip()[-1500:]}")
        findings.extend(scan_file_policy(rel))
        findings.extend(run_ruff([rel]))
    elif Path(rel).suffix in {".ts", ".tsx", ".js", ".jsx"} and rel.startswith("parlant-agent-web/"):
        findings.extend(scan_file_policy(rel))
        findings.extend(run_tsc())
        findings.extend(run_oxlint([rel]))
    elif Path(rel).suffix in {".yml", ".yaml", ".sh"}:
        findings.extend(scan_file_policy(rel))
    # 依赖清单变更触发 SCA
    base = Path(rel).name
    if base in {"package.json", "package-lock.json"}:
        findings.extend(run_sca_npm())
    elif base in {"pyproject.toml", "uv.lock"}:
        app = app_dir(rel)
        if app in {"parlant-agent-server", "parlant-agent-runtime"}:
            # pip-audit 全量扫描较慢（分钟级），不在编辑期运行；交付前用 /security-scan 阻断复核
            out(f"[harness] {rel} 已变更：交付前请运行 /security-scan 做 Python SCA（pip-audit）复核。\n")
    if findings:
        out("❌ Post-edit gate 失败：\n" + "\n".join(f"- {x}" for x in findings))
        return 2
    return 0


def collect_delivery_findings(files: list[str], *, include_sca: bool = False) -> tuple[list[str], list[str]]:
    findings: list[str] = []
    warnings: list[str] = []
    findings.extend(check_blocked_files(files))
    for rel in files:
        findings.extend(scan_file_policy(rel))
    findings.extend(run_ruff(files))
    findings.extend(run_mypy(files))
    b_block, b_warn = run_bandit(files)
    findings.extend(b_block)
    warnings.extend(b_warn)
    if any(app_dir(f) == "parlant-agent-web" for f in files):
        findings.extend(run_tsc())
        findings.extend(run_oxlint(files))
    findings.extend(check_test_and_ac_policy(files))
    findings.extend(run_tests(files))
    if include_sca:
        warnings.extend(run_sca_npm())
        for app in ("parlant-agent-server", "parlant-agent-runtime"):
            if any(app_dir(f) == app for f in files):
                warnings.extend(run_sca_python(app))
    return findings, warnings


def stop_main(force: bool = False) -> int:
    data = read_hook_input()
    if not force and data.get("stop_hook_active"):
        # 防止 stop hook 无限循环；本轮先放行，下一轮用户再触发
        return 0
    files = changed_files()
    if not files:
        return 0
    findings, warnings = collect_delivery_findings(files)
    if warnings:
        out("⚠️ Harness 告警：\n" + "\n".join(f"- {x}" for x in warnings))
    if findings:
        out(
            "❌ 交付门禁未通过（.claude/rules/ 工程规范）：\n"
            + "\n".join(f"- {x}" for x in findings)
            + "\n修复后重新收尾；若确属误报，请按规则调整实现/测试，不要绕过门禁。"
        )
        return 2
    return 0


def security_main() -> int:
    files = changed_files()
    findings: list[str] = []
    findings.extend(check_blocked_files(files))
    for rel in files:
        findings.extend(scan_file_policy(rel))
    b_block, b_warn = run_bandit(files)
    findings.extend(b_block)
    sca = run_sca_npm() + run_sca_python("parlant-agent-server") + run_sca_python("parlant-agent-runtime")
    if sca:
        findings.extend(sca)
    if b_warn:
        out("⚠️ SAST 低危告警：\n" + "\n".join(f"- {x}" for x in b_warn))
    if findings:
        out("❌ Security scan 未通过：\n" + "\n".join(f"- {x}" for x in findings))
        return 2
    out("✅ Security scan 通过（policy/secret/bandit/SCA）", stream=sys.stdout)
    return 0


PRE_BASH_DENY = [
    (re.compile(r"\brm\s+-rf\s+(?:/|~|\$HOME)(?:\s|$)"), "禁止删除根/家目录"),
    (re.compile(r"\bgit\s+push\b[^\n]*(?:--force(?!-with-lease)|-f\b)[^\n]*(?:\bmain\b|\bmaster\b)"), "禁止 force push main/master"),
    (re.compile(r"\b(?:curl|wget)\b[^\n]*\|\s*(?:ba?sh|zsh)\b"), "禁止把远程脚本直接管道给 shell"),
    (re.compile(r"\bchmod\s+-R\s+777\s+/(?:\s|$)"), "禁止 chmod 777 根目录"),
    (re.compile(r"\bgit\s+add\b[^\n]*(?:^|\s)\.env(?:\s|$)"), "禁止把 .env 加入 git"),
    (re.compile(r"\bgit\s+add\b[^\n]*--force[^\n]*\.env"), "禁止把 .env 加入 git"),
]


def pre_bash_main() -> int:
    data = read_hook_input()
    cmd = str((data.get("tool_input") or {}).get("command") or "")
    for pat, reason in PRE_BASH_DENY:
        if pat.search(cmd):
            print(json.dumps({
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": f"[harness] {reason}：{cmd[:160]}",
                }
            }, ensure_ascii=False))
            return 0
    return 0


def session_start_main() -> int:
    missing = []
    for app in ("parlant-agent-runtime", "parlant-agent-server"):
        if not (ROOT / app / ".venv" / "bin" / "ruff").exists():
            missing.append(f"{app}: ruff")
    if not (ROOT / "parlant-agent-web" / "node_modules" / ".bin" / "tsc").exists():
        missing.append("parlant-agent-web: node_modules")
    if missing:
        print(f"[harness] 提示：缺少检查工具（{', '.join(missing)}），请先 `uv sync`（Python 子应用）/ `npm install`（web）。")
    print("[harness] 已加载 .claude/rules/；交付前会自动运行 lint/typecheck/SAST/AC 测试门禁（/quality-gate 可手动全量）。")
    return 0


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode == "post-edit":
        return post_edit_main()
    if mode == "stop":
        return stop_main(force=False)
    if mode == "full":
        return stop_main(force=True)
    if mode == "security":
        return security_main()
    if mode == "pre-bash":
        return pre_bash_main()
    if mode == "session-start":
        return session_start_main()
    out(f"unknown mode: {mode}")
    return 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        out(f"[harness] 内部错误：{type(exc).__name__}: {exc}")
        raise SystemExit(1)
