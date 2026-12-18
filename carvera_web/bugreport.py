"""Bug reports ("Nahlásit problém"): one folder with everything needed to diagnose a problem.

    carvera_web/bugreports/<YYYYMMDD-HHMMSS>-<slug>/      (gitignored)
        report.md            description, time, versions, browser, current snapshot, last events
        bugreport.json       machine-readable metadata (used by the list endpoint)
        state_history.jsonl  ~15 min of state samples (first line full, then only changed fields)
        events.jsonl         all hub events from that window
        serial_tail.log      last serial lines the adapter saw (Controller serial listener)
        carvera_web.log      tail (~2000 lines) of carvera_web/logs/carvera_web.log
        client.json          browser info + captured JS errors
        job/                 optional: meta.json, input/, out/ of the related job (files > 20 MB skipped)

Without a job chosen by the user, the job that sent the file selected in the Controller is linked
automatically (upload history). At most MAX_REPORTS reports / MAX_REPORTS_BYTES are kept (oldest
deleted when a new one is created).

Writing happens in a worker thread (git / pcb2gcode subprocesses). The folder is first built as
`.tmp-<name>` and renamed at the end, so a half-written report never shows up in the list.
Nothing secret exists in the hub; the per-process CSRF token is still scrubbed from every text file.
"""

from __future__ import annotations

import json
import os
import platform
import re
import secrets
import shutil
import subprocess
import sys
import time
import unicodedata
from datetime import datetime
from pathlib import Path

from . import core, logsetup

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)
DEFAULT_BUGREPORTS_DIR = os.path.join(HERE, "bugreports")

NAME_RE = re.compile(r"^\d{8}-\d{6}-[a-z0-9]+(?:-[a-z0-9]+)*$")
MAX_DESCRIPTION = 20000
MAX_ATTACH_FILE = 20 * 1024 * 1024  # skip job files larger than this
MAX_ATTACH_TOTAL = 100 * 1024 * 1024
LOG_TAIL_LINES = 2000
MAX_JS_ERRORS = 50
MAX_CLIENT_STR = 4000
LIST_LIMIT = 50
MAX_REPORTS = 50  # older reports are deleted when a new one is created
MAX_REPORTS_BYTES = 500 * 1024 * 1024  # and the oldest ones until all reports together fit


def slugify(text: str, max_len: int = 40) -> str:
    """ASCII `[a-z0-9-]` slug from the first words of the first non-empty line (never empty, never '..')."""
    first = next((ln for ln in (text or "").splitlines() if re.search(r"\w", ln)), "")
    ascii_text = unicodedata.normalize("NFKD", first).encode("ascii", "ignore").decode().lower()
    words = re.findall(r"[a-z0-9]+", ascii_text)
    slug = ""
    for w in words:
        cand = (slug + "-" + w) if slug else w
        if len(cand) > max_len:
            break
        slug = cand
    if not slug and words:
        slug = words[0][:max_len]
    return slug or "report"


def _author(user) -> dict | None:
    """{"name", "email"} of the reporting user or None (a `team` of older callers is dropped)."""
    if not isinstance(user, dict) or not user.get("name"):
        return None
    email = user.get("email")
    return {"name": str(user["name"]), "email": email if isinstance(email, str) and email else None}


def _run(cmd, cwd=None, timeout=5.0) -> str | None:
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                           env=dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0"))
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def git_info(repo: str = REPO_ROOT) -> dict:
    """Local-only git state (rev-parse / status, never fetch)."""
    sha = _run(["git", "rev-parse", "HEAD"], cwd=repo)
    if sha is None:
        return {"commit": None, "dirty": None, "changes": []}
    status = _run(["git", "status", "--porcelain", "--untracked-files=normal"], cwd=repo) or ""
    changes = [ln for ln in status.splitlines() if ln.strip()]
    branch = (_run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=repo) or "").strip()
    subject = (_run(["git", "log", "-1", "--format=%s (%ci)"], cwd=repo) or "").strip()
    return {"commit": sha.strip(), "branch": branch, "subject": subject, "dirty": bool(changes),
            "changes": changes[:200]}


def _pkg_version(name: str) -> str:
    try:
        from importlib.metadata import version

        return version(name)
    except Exception:  # noqa: BLE001
        return "-"


def _pcb2gcode_version() -> str:
    try:
        from .jobs import pcbcam

        exe = shutil.which(pcbcam.job.PCB2GCODE_BIN)
    except Exception:  # noqa: BLE001
        exe = shutil.which("pcb2gcode")
    if not exe:
        return "nenalezen v PATH"
    out = _run([exe, "--version"], timeout=5.0)
    return "%s (%s)" % ((out or "?").strip().replace("\n", " | "), exe)


def _clip(v, n=MAX_CLIENT_STR):
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str)
    return s if len(s) <= n else s[:n] + "…"


def clean_client(client) -> dict:
    """Bounded copy of the client-side info (JS errors, URL, viewport, UI log)."""
    if not isinstance(client, dict):
        return {}
    out = {}
    for k in ("url", "view", "viewport", "language", "time", "job_open", "secure_context", "notification"):
        if k in client and client[k] is not None:
            out[k] = _clip(client[k], 500)
    errs = client.get("js_errors")
    if isinstance(errs, list):
        out["js_errors"] = [
            {k: _clip(e.get(k), MAX_CLIENT_STR) for k in ("ts", "kind", "message", "source", "line", "col", "stack")
             if isinstance(e, dict) and e.get(k) is not None}
            for e in errs[-MAX_JS_ERRORS:] if isinstance(e, dict)
        ]
    ui = client.get("ui_log")
    if isinstance(ui, list):
        out["ui_log"] = [_clip(x, 500) for x in ui[:100]]
    return out


class BugReportStore:
    def __init__(self, root: str | None = None, repo_root: str = REPO_ROOT, log_file_fn=logsetup.current_log_file):
        self.root = Path(root or DEFAULT_BUGREPORTS_DIR)
        self.repo_root = repo_root
        self.log_file_fn = log_file_fn

    # ---------------------------------------------------------------- list
    def list(self) -> list[dict]:
        if not self.root.is_dir():
            return []
        out = []
        for d in sorted(self.root.iterdir(), reverse=True):
            if not (d.is_dir() and NAME_RE.match(d.name)):
                continue
            meta = {}
            try:
                meta = json.loads((d / "bugreport.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
            desc = str(meta.get("description") or "")
            first = next((ln.strip() for ln in desc.splitlines() if ln.strip()), "")
            out.append({"name": d.name, "created": meta.get("created"), "summary": first[:160],
                        "job_id": meta.get("job_id")})
            if len(out) >= LIST_LIMIT:
                break
        return out

    # ---------------------------------------------------------------- create
    @staticmethod
    def validate(body: dict, author: dict | None = None) -> dict:
        """`author`: {"name", "email"} of the reporting user (server.request_user) or None. The server
        sets req["via_relay"] for a report sent through the relay."""
        desc = body.get("description")
        if not isinstance(desc, str) or not desc.strip():
            raise core.ActionError("invalid_description", "Popis problému je povinný.", 400)
        desc = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", desc).strip()
        if len(desc) > MAX_DESCRIPTION:
            raise core.ActionError("invalid_description", "Popis je moc dlouhý (max %d znaků)." % MAX_DESCRIPTION, 400)
        job_id = body.get("job_id") or None
        if job_id is not None:
            from .jobs import check_job_id

            check_job_id(job_id)
        attach = core.validate_bool(body.get("attach_job", False), "attach_job")
        if attach and not job_id:
            raise core.ActionError("invalid_attach", "Přiložit vstupy/výstupy lze jen s vybraným jobem.", 400)
        return {"description": desc, "job_id": job_id, "attach_job": attach, "client": clean_client(body.get("client")),
                "author": _author(author), "feedback_id": None, "title": None, "via_relay": False}

    @staticmethod
    def for_feedback(item: dict, client=None) -> dict:
        """Request for create() from a „Chyby a nápady“ bug item (author, id, title, description)."""
        desc = item.get("title") or ""
        if item.get("description"):
            desc += "\n\n" + item["description"]
        return {"description": desc[:MAX_DESCRIPTION], "job_id": None, "attach_job": False,
                "client": clean_client(client), "author": _author(item.get("author")), "feedback_id": item.get("id"),
                "title": item.get("title"), "via_relay": False}

    def _new_dir_name(self, description: str, now: datetime) -> str:
        base = "%s-%s" % (now.strftime("%Y%m%d-%H%M%S"), slugify(description))
        name, i = base, 2
        while (self.root / name).exists():
            name = "%s-%d" % (base, i)
            i += 1
        if not NAME_RE.match(name):  # cannot happen (slugify output), but never write outside root
            raise core.ActionError("invalid_name", "Neplatný název hlášení.", 500)
        return name

    def create(self, req: dict, *, hub, jobs, adapter, user_agent: str = "", secret: str | None = None,
               now: datetime | None = None) -> dict:
        """`req` from validate(). Returns {"name", "path", "files"}."""
        now = now or datetime.now()
        job_meta = None
        if req["job_id"]:
            job_meta = jobs.get(req["job_id"])  # 404 if it does not exist
        self.root.mkdir(parents=True, exist_ok=True)
        name = self._new_dir_name(req.get("title") or req["description"], now)
        final = self.root / name
        if final.resolve().parent != self.root.resolve():
            raise core.ActionError("invalid_name", "Neplatný název hlášení.", 500)
        tmp = self.root / (".tmp-%s-%s" % (name, secrets.token_hex(3)))
        tmp.mkdir()
        redact = _redactor(secret)
        try:
            notes: list[str] = []
            snap = hub.snapshot()
            events = hub.event_history()
            serial = hub.serial_history()
            _write_jsonl(tmp / "state_history.jsonl", hub.state_history())
            _write_jsonl(tmp / "events.jsonl", events)
            (tmp / "serial_tail.log").write_text(
                "".join("%s [%s] %s\n" % (_fmt_ts(ts, ms=True), "-" if k is None else k, line) for ts, k, line in serial)
                or "(žádné řádky – adapter neregistroval serial listener nebo stroj nic neposlal)\n",
                encoding="utf-8")
            log_file = self.log_file_fn() if self.log_file_fn else None
            if log_file and os.path.isfile(log_file):
                lines = logsetup.tail_lines(log_file, LOG_TAIL_LINES)
                (tmp / "carvera_web.log").write_text(redact("\n".join(lines) + "\n"), encoding="utf-8")
            else:
                notes.append("carvera_web.log: logování do souboru není aktivní (testy / vlastní spuštění).")
            client = req["client"]
            (tmp / "client.json").write_text(redact(json.dumps(client, ensure_ascii=False, indent=2)), encoding="utf-8")
            attached: list[str] = []
            if req["attach_job"] and job_meta is not None:
                attached, skipped = _copy_job(jobs.job_dir(req["job_id"]), tmp / "job")
                notes += skipped
            auto_job_id = None
            if not req["job_id"]:
                auto_job_id = _job_of_selected_file(jobs, snap)
                if auto_job_id:
                    try:
                        job_meta = jobs.get(auto_job_id)
                    except Exception:  # noqa: BLE001 - corrupt / deleted meanwhile
                        auto_job_id = None
            meta = {"name": name, "created": now.timestamp(), "created_iso": now.isoformat(timespec="seconds"),
                    "description": req["description"], "job_id": req["job_id"] or auto_job_id,
                    "job_auto_linked": bool(auto_job_id), "attach_job": req["attach_job"],
                    "user_agent": user_agent[:500], "author": _author(req.get("author")),
                    "feedback_id": req.get("feedback_id"), "via_relay": bool(req.get("via_relay"))}
            (tmp / "bugreport.json").write_text(redact(json.dumps(meta, ensure_ascii=False, indent=2)), encoding="utf-8")
            if auto_job_id:
                notes.append("job %s přiřazen automaticky podle souboru vybraného v Controlleru (%s)"
                             % (auto_job_id, snap.get("file")))
            report = self._report_md(name, now, req, job_meta, snap, events, client, user_agent, adapter,
                                     attached, notes, len(serial))
            (tmp / "report.md").write_text(redact(report), encoding="utf-8")
            os.rename(tmp, final)
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise
        files = sorted(str(p.relative_to(final)) for p in final.rglob("*") if p.is_file())
        self.prune(keep=name)
        return {"name": name, "path": str(final), "files": files}

    def prune(self, keep: str | None = None, max_reports: int = MAX_REPORTS,
              max_bytes: int = MAX_REPORTS_BYTES) -> list[str]:
        """Delete the oldest reports beyond `max_reports` / `max_bytes` (never `keep`). Returns names."""
        if not self.root.is_dir():
            return []
        dirs = sorted((d for d in self.root.iterdir()
                       if d.is_dir() and not d.is_symlink() and NAME_RE.match(d.name)), reverse=True)  # newest first
        removed, total = [], 0
        for i, d in enumerate(dirs):
            size = _dir_size(d)
            if d.name != keep and (i >= max_reports or total + size > max_bytes):
                shutil.rmtree(d, ignore_errors=True)
                removed.append(d.name)
                continue
            total += size
        for p in self.root.glob(".tmp-*"):  # leftovers of a crash while writing
            try:
                if p.is_dir() and time.time() - p.stat().st_mtime > 3600:
                    shutil.rmtree(p, ignore_errors=True)
            except OSError:
                pass
        return removed

    # ---------------------------------------------------------------- report.md
    def _report_md(self, name, now, req, job_meta, snap, events, client, user_agent, adapter, attached, notes,
                   n_serial) -> str:
        git = git_info(self.repo_root)
        info = {}
        mi = getattr(adapter, "machine_info", None)
        if callable(mi):
            try:
                info = mi() or {}
            except Exception as e:  # noqa: BLE001
                info = {"error": str(e)}
        fake = hasattr(adapter, "set_scenario")
        L = []
        L.append("# Bug report %s\n" % name)
        L.append("- **Vytvořeno:** %s" % now.isoformat(timespec="seconds"))
        L.append("- **Režim:** %s" % ("FAKE (simulace, bez Controlleru)" if fake else "Controller (launcher)"))
        author = _author(req.get("author"))
        if author:
            L.append("- **Nahlásil:** %s%s" % (author["name"], " <%s>" % author["email"] if author["email"] else ""))
        else:
            L.append("- **Nahlásil:** neznámý (uživatel nevyplnil jméno)")
        L.append("- **Přes relay:** %s" % ("ano" if req.get("via_relay") else "ne"))
        if req.get("feedback_id"):
            L.append("- **Položka „Chyby a nápady“:** `%s` (feedback/%s.json)" % (req["feedback_id"], req["feedback_id"]))
        if job_meta:
            L.append("- **Job:** %s – „%s“ (%s, stav %s)%s" % (
                job_meta.get("id"), job_meta.get("name"), job_meta.get("type"), job_meta.get("status"),
                ", vstupy/výstupy přiloženy v `job/`" if req["attach_job"] else ""))
        else:
            L.append("- **Job:** –")
        L.append("\n## Popis\n")
        L.append(req["description"])
        L.append("\n## Verze\n")
        if git.get("commit"):
            L.append("- carvera_web + pcbcam (stejné repo): commit `%s` (%s) %s, větev `%s`" % (
                git["commit"][:12], git.get("subject", ""), "**DIRTY – necommitnuté změny**" if git["dirty"] else "čistý",
                git.get("branch", "")))
        else:
            L.append("- git: nedostupný")
        L.append("- Carvera Controller: %s" % (info.get("controller_version") or getattr(adapter, "controller_version", "?")))
        fw = info.get("firmware_version")
        L.append("- Firmware stroje: %s%s" % (fw or "neznámý (stroj nepřipojen / Controller verzi ještě nezjistil)",
                                              " (community)" if info.get("community_firmware") and fw else ""))
        if info.get("model"):
            L.append("- Model stroje: %s" % info["model"])
        L.append("- pcb2gcode: %s" % _pcb2gcode_version())
        L.append("- Python: %s (%s)" % (sys.version.split()[0], sys.executable))
        L.append("- aiohttp %s, kivy %s" % (_pkg_version("aiohttp"), _pkg_version("kivy")))
        L.append("- OS: %s; session %s / %s" % (platform.platform(), os.environ.get("XDG_CURRENT_DESKTOP", "-"),
                                                os.environ.get("XDG_SESSION_TYPE", "-")))
        L.append("- PID %d, běží od %s" % (os.getpid(), _process_start()))
        if git.get("changes"):
            L.append("\n<details><summary>git status --porcelain (%d)</summary>\n\n```\n%s\n```\n</details>" % (
                len(git["changes"]), "\n".join(git["changes"][:60])))
        L.append("\n## Prohlížeč\n")
        L.append("- User-Agent: `%s`" % (user_agent or "-"))
        for k in ("url", "view", "viewport", "language", "secure_context", "notification", "job_open"):
            if k in client:
                L.append("- %s: `%s`" % (k, client[k]))
        errs = client.get("js_errors") or []
        L.append("\n### JS chyby (%d)\n" % len(errs))
        if errs:
            for e in errs:
                L.append("- `%s` %s %s:%s:%s" % (e.get("ts", ""), e.get("kind", "error"), e.get("source", ""),
                                                 e.get("line", ""), e.get("col", "")))
                L.append("  ```\n  %s\n  ```" % (e.get("message", "") + ("\n" + e["stack"] if e.get("stack") else ""))
                         .replace("\n", "\n  "))
        else:
            L.append("žádné")
        L.append("\n## Aktuální stav (snapshot)\n")
        L.append("```json\n%s\n```" % json.dumps(snap, ensure_ascii=False, indent=2, default=str))
        L.append("\n## Posledních 20 událostí (všechny v events.jsonl)\n")
        for e in events[-20:]:
            rest = {k: v for k, v in e.items() if k not in ("ts", "type", "id")}
            L.append("- %s `%s` %s" % (_fmt_ts(e.get("ts", 0)), e.get("type"), json.dumps(rest, ensure_ascii=False)
                                       if rest else ""))
        if not events:
            L.append("žádné")
        L.append("\n## Soubory\n")
        L.append("- `state_history.jsonl` – vzorky stavu (max. 1/s, jen při změně, ~15 min; 1. řádek celý snapshot, "
                 "další jen změněná pole)")
        L.append("- `events.jsonl` – události hubu za ~15 min")
        L.append("- `serial_tail.log` – posledních %d řádků ze sériové linky (přes Controller)" % n_serial)
        L.append("- `carvera_web.log` – konec logu (Controller + Kivy + web)")
        L.append("- `client.json` – info z prohlížeče, JS chyby, posledních pár řádků z panelu Události")
        if attached:
            L.append("- `job/` – %d souborů jobu (%s)" % (len(attached), ", ".join(attached[:30])))
        for n in notes:
            L.append("- pozn.: %s" % n)
        L.append("\n## Pro Clauda\n")
        L.append("Kód: `carvera_web/` (README.md, adapter.py = jediné místo s interními názvy Controlleru). "
                 "Testy: `carvera_web/.venv/bin/python -m pytest carvera_web/tests -q`. Fake režim: "
                 "`carvera_web/.venv/bin/python -m carvera_web.fake_server`. Restart bez rizika: "
                 "`deploy/carvera-web-restart.sh`.")
        return "\n".join(L) + "\n"


# ---------------------------------------------------------------- helpers
def _redactor(secret: str | None):
    if not secret:
        return lambda s: s
    return lambda s: s.replace(secret, "[CSRF-REDACTED]")


def _fmt_ts(ts, ms=False) -> str:
    try:
        dt = datetime.fromtimestamp(float(ts))
    except (TypeError, ValueError, OSError):
        return "?"
    return dt.strftime("%Y-%m-%d %H:%M:%S") + (".%03d" % (dt.microsecond // 1000) if ms else "")


def _process_start() -> str:
    try:
        with open("/proc/self/stat") as f:
            start_ticks = int(f.read().rsplit(")", 1)[1].split()[19])
        with open("/proc/uptime") as f:
            uptime = float(f.read().split()[0])
        started = time.time() - uptime + start_ticks / os.sysconf("SC_CLK_TCK")
        return _fmt_ts(started)
    except Exception:  # noqa: BLE001
        return "?"


def _dir_size(d: Path) -> int:
    total = 0
    for p in d.rglob("*"):
        try:
            if p.is_file() and not p.is_symlink():
                total += p.stat().st_size
        except OSError:
            pass
    return total


def _job_of_selected_file(jobs, snap: dict) -> str | None:
    """Web job that sent the file currently selected/playing in the Controller (upload history)."""
    find = getattr(jobs, "find_job_by_sd_name", None)
    name = os.path.basename(str((snap or {}).get("file") or ""))
    if not callable(find) or not name:
        return None
    try:
        return find(name)
    except Exception:  # noqa: BLE001
        return None


def _write_jsonl(path: Path, items) -> None:
    with open(path, "w", encoding="utf-8") as f:
        for it in items:
            f.write(json.dumps(it, ensure_ascii=False, default=str) + "\n")


def _copy_job(src: Path, dest: Path) -> tuple[list[str], list[str]]:
    """Copy meta.json + input/ + out/ (no sd/ history copies, no symlinks, no hidden temp files).
    Files > MAX_ATTACH_FILE are skipped; copying stops at MAX_ATTACH_TOTAL."""
    copied, notes, total = [], [], 0
    candidates = [src / "meta.json"]
    for sub in ("input", "out"):
        d = src / sub
        if d.is_dir() and not d.is_symlink():
            candidates += sorted(p for p in d.rglob("*"))
    for p in candidates:
        if p.is_symlink() or not p.is_file() or p.name.startswith("."):
            continue
        rel = p.relative_to(src)
        size = p.stat().st_size
        if size > MAX_ATTACH_FILE:
            notes.append("job/%s vynechán (%.1f MB > %d MB)" % (rel, size / 2**20, MAX_ATTACH_FILE // 2**20))
            continue
        if total + size > MAX_ATTACH_TOTAL:
            notes.append("job/%s a další vynechány (celkem > %d MB)" % (rel, MAX_ATTACH_TOTAL // 2**20))
            break
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(p, target)
        total += size
        copied.append(str(rel))
    return copied, notes
