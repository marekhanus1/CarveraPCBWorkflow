"""„Chyby a nápady“: a small board of bug reports and feature ideas from the hub's users.

Identity (no login on the local web): the page sends the header
`X-CW-User: <encodeURIComponent(JSON.stringify({"name"}))>` and `parse_user()` turns it into
`{"name", "email": None}` (a `team` / `email` key in it is ignored). Through the relay the hub trusts
only the relay's `X-CW-Relay-User` (`parse_relay_user()` -> `{"name", "email"}`, name derived from the
e-mail when the relay has none, see security.py). Stored users are `{"name", "email"}` (email None
for a local user); older records with a `team` key load fine, the team is dropped.

Storage (`FeedbackStore`): one JSON file per item, `<root>/<id>.json` (default
`carvera_web/feedback/`, gitignored; `--feedback DIR` / CARVERA_WEB_FEEDBACK_DIR). Writes are atomic
(temp file + rename) under one lock; reads use an mtime-checked in-memory cache. The store is the only
place that knows the on-disk layout, so it can later be swapped for another backend (e.g. the company
platform) behind the same methods.

Item:
    {"id": "YYYYMMDD-HHMMSS-<4 hex>", "kind": "bug"|"idea", "title", "description",
     "author": {"name", "email"}, "created_at": "...Z", "status": "new"|"in_progress"|"done"|"rejected",
     "status_history": [{"status", "by", "at", "note"}], "votes": [{"name", "email"}],
     "comments": [{"id", "author", "text", "at"}], "bugreport": "<bugreports dir name>" | null}

A "bug" item gets the diagnostic bug report (bugreport.py) attached by the server: `bugreport` is the
folder name in carvera_web/bugreports/.
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import tempfile
import threading
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote

from . import core

log = logging.getLogger("carvera_web.feedback")

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_FEEDBACK_DIR = os.path.join(HERE, "feedback")

ID_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{4}$")
KINDS = ("bug", "idea")
STATUSES = ("new", "in_progress", "done", "rejected")
MAX_ITEMS = 2000
MAX_COMMENTS = 200
MAX_TITLE = 120
MAX_DESCRIPTION = 5000
MAX_COMMENT = 2000
MAX_NOTE = 500
MAX_NAME = 40
MAX_EMAIL = 254
MAX_USER_HEADER = 1000  # chars of the raw (URL-encoded) header
EXCERPT = 200

USER_REQUIRED = "Nejdřív vyplň své jméno."


class FeedbackError(core.ActionError):
    """ActionError whose JSON form carries the Czech message in `error` (contract of the board API)."""

    def to_dict(self) -> dict:
        return {"ok": False, "error": self.message, "message": self.message, "code": self.code}


# ------------------------------------------------------------------ text / identity helpers
_WS_RE = re.compile(r"\s+")


def _strip_controls(s: str, keep_newlines: bool) -> str:
    out = []
    for ch in s:
        if keep_newlines and ch in "\n\t":
            out.append(ch)
        elif unicodedata.category(ch) in ("Cc", "Cs") or ch in "  ":
            continue
        else:
            out.append(ch)
    return "".join(out)


def clean_line(value) -> str:
    """One-line text: NFC, no control chars, whitespace collapsed, stripped ('' for non-strings)."""
    if not isinstance(value, str):
        return ""
    s = unicodedata.normalize("NFC", value)
    s = "".join(" " if ch.isspace() else ch for ch in s)  # tabs / newlines separate words
    s = _strip_controls(s, keep_newlines=False)
    return _WS_RE.sub(" ", s).strip()


def clean_text(value) -> str:
    """Multi-line text: NFC, \\r\\n -> \\n, no control chars except newline/tab, stripped."""
    if not isinstance(value, str):
        return ""
    s = unicodedata.normalize("NFC", value).replace("\r\n", "\n").replace("\r", "\n")
    return _strip_controls(s, keep_newlines=True).strip()


_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+$")


def clean_email(value) -> str | None:
    """A plausible e-mail address (one '@', no spaces, ≤ 254 chars) or None."""
    if not isinstance(value, str):
        return None
    e = clean_line(value)
    return e if e and len(e) <= MAX_EMAIL and _EMAIL_RE.match(e) else None


def name_from_email(email: str) -> str:
    """'jan.novak@x' -> 'Jan Novak' (local part split on . _ -, every word capitalised)."""
    local = email.split("@", 1)[0]
    words = [w.capitalize() for w in re.split(r"[._-]+", local) if w]
    return clean_line(" ".join(words) or local)[:MAX_NAME].strip()


def clean_user(data) -> dict | None:
    """{"name", "email"} of a stored / sent user: name 1–40 chars after cleaning (derived from the
    e-mail when missing), email a valid address or None. A `team` key (older data) is ignored.
    Else None."""
    if not isinstance(data, dict):
        return None
    email = clean_email(data.get("email"))
    name = data.get("name")
    name = clean_line(name) if isinstance(name, str) else ""
    if not name and email:
        name = name_from_email(email)
    if not 1 <= len(name) <= MAX_NAME:
        return None
    return {"name": name, "email": email}


def _decode_header(header) -> dict | None:
    if not header or not isinstance(header, str) or len(header) > MAX_USER_HEADER:
        return None
    try:
        data = json.loads(unquote(header.strip(), errors="strict"))
    except (ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def parse_user(header: str | None) -> dict | None:
    """Value of the local X-CW-User header -> {"name", "email": None} or None (missing / invalid).
    The browser's header is not trusted for an e-mail (only the relay is)."""
    data = _decode_header(header)
    return clean_user({"name": data.get("name")}) if data else None


def parse_relay_user(header: str | None) -> dict | None:
    """Value of X-CW-Relay-User (URL-encoded JSON {"email", "name"}, set by the uplink agent from the
    relay's login) -> {"name", "email"} or None. Only read for requests with a valid relay secret."""
    data = _decode_header(header)
    if not data or clean_email(data.get("email")) is None:
        return None
    return clean_user(data)


def user_key(user: dict | None) -> str | None:
    """Identity for votes: the e-mail when known, else the name (case-insensitive)."""
    if not user:
        return None
    email = user.get("email")
    if isinstance(email, str) and email:
        return "e:" + email.casefold()
    return "n:" + str(user.get("name", "")).casefold()


def now_iso(now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.astimezone()
    return now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def check_id(item_id) -> str:
    if not isinstance(item_id, str) or not ID_RE.match(item_id):
        raise FeedbackError("feedback_not_found", "Položka neexistuje.", 404)
    return item_id


# ------------------------------------------------------------------ store
class FeedbackStore:
    def __init__(self, root: str | None = None):
        self.root = Path(root or DEFAULT_FEEDBACK_DIR)
        self._lock = threading.RLock()
        self._cache: dict[str, tuple[int, dict]] = {}  # id -> (mtime_ns, item)

    # ---- disk -------------------------------------------------------------------------
    def _path(self, item_id: str) -> Path:
        return self.root / (check_id(item_id) + ".json")

    def _write(self, item: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        path = self._path(item["id"])
        fd, tmp = tempfile.mkstemp(prefix=".%s." % path.name, suffix=".tmp", dir=self.root)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(item, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        try:
            self._cache[item["id"]] = (path.stat().st_mtime_ns, item)
        except OSError:
            self._cache.pop(item["id"], None)

    def _read(self, item_id: str) -> dict:
        path = self._path(item_id)
        try:
            mtime = path.stat().st_mtime_ns
        except OSError:
            self._cache.pop(item_id, None)
            raise FeedbackError("feedback_not_found", "Položka neexistuje.", 404) from None
        cached = self._cache.get(item_id)
        if cached and cached[0] == mtime:
            return cached[1]
        try:
            item = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise FeedbackError("feedback_corrupt", "Položka je poškozená.", 500) from None
        if not isinstance(item, dict) or item.get("id") != item_id:
            raise FeedbackError("feedback_corrupt", "Položka je poškozená.", 500)
        item = _normalize(item)
        self._cache[item_id] = (mtime, item)
        return item

    def _ids(self) -> list[str]:
        if not self.root.is_dir():
            return []
        out = []
        for p in self.root.iterdir():
            if p.suffix == ".json" and ID_RE.match(p.stem) and p.is_file() and not p.is_symlink():
                out.append(p.stem)
        return out

    def _all(self) -> list[dict]:
        items = []
        ids = self._ids()
        for stale in set(self._cache) - set(ids):
            self._cache.pop(stale, None)
        for item_id in ids:
            try:
                items.append(self._read(item_id))
            except core.ActionError as e:
                log.warning("feedback %s skipped: %s", item_id, e.message)
        items.sort(key=lambda it: (it.get("created_at") or "", it["id"]), reverse=True)
        return items

    def _new_id(self, now: datetime) -> str:
        local = now.astimezone() if now.tzinfo else now
        for _ in range(20):
            item_id = local.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2)
            if not (self.root / (item_id + ".json")).exists():
                return item_id
        raise FeedbackError("id_collision", "Nepodařilo se vytvořit ID položky.", 500)  # pragma: no cover

    # ---- validation ----------------------------------------------------------------------
    @staticmethod
    def validate_new(body: dict) -> dict:
        kind = body.get("kind")
        if kind not in KINDS:
            raise FeedbackError("invalid_kind", "Typ musí být chyba (bug) nebo nápad (idea).", 400)
        title = clean_line(body.get("title"))
        if not title:
            raise FeedbackError("invalid_title", "Název je povinný.", 400)
        if len(title) > MAX_TITLE:
            raise FeedbackError("invalid_title", "Název je moc dlouhý (max %d znaků)." % MAX_TITLE, 400)
        desc = body.get("description", "")
        if desc is None:
            desc = ""
        if not isinstance(desc, str):
            raise FeedbackError("invalid_description", "Popis musí být text.", 400)
        desc = clean_text(desc)
        if len(desc) > MAX_DESCRIPTION:
            raise FeedbackError("invalid_description", "Popis je moc dlouhý (max %d znaků)." % MAX_DESCRIPTION, 400)
        return {"kind": kind, "title": title, "description": desc}

    @staticmethod
    def _require_user(user) -> dict:
        u = clean_user(user)
        if u is None:
            raise FeedbackError("user_required", USER_REQUIRED, 400)
        return u

    # ---- API ---------------------------------------------------------------------------
    def create(self, kind: str, title: str, description: str, author: dict, now: datetime | None = None) -> dict:
        req = self.validate_new({"kind": kind, "title": title, "description": description})
        author = self._require_user(author)
        now = now or datetime.now(timezone.utc)
        with self._lock:
            if len(self._ids()) >= MAX_ITEMS:
                raise FeedbackError("too_many_items", "Nástěnka je plná (max %d položek)." % MAX_ITEMS, 413)
            ts = now_iso(now)
            item = {"id": self._new_id(now), **req, "author": author, "created_at": ts, "status": "new",
                    "status_history": [{"status": "new", "by": author, "at": ts, "note": ""}],
                    "votes": [], "comments": [], "bugreport": None}
            self._write(item)
            return _copy(item)

    def get(self, item_id: str) -> dict:
        with self._lock:
            return _copy(self._read(check_id(item_id)))

    def list(self, kind: str | None = None, status: str | None = None, user: dict | None = None) -> dict:
        if kind not in (None, "") and kind not in KINDS:
            raise FeedbackError("invalid_kind", "Neplatný filtr typu (bug | idea).", 400)
        if status not in (None, "") and status not in STATUSES:
            raise FeedbackError("invalid_status", "Neplatný filtr stavu.", 400)
        with self._lock:
            items = self._all()
        if status:
            items = [it for it in items if it["status"] == status]
        counts = {"all": len(items), "bug": sum(it["kind"] == "bug" for it in items),
                  "idea": sum(it["kind"] == "idea" for it in items)}
        if kind:
            items = [it for it in items if it["kind"] == kind]
        key = user_key(clean_user(user))
        return {"items": [summary(it, key) for it in items], "counts": counts}

    def set_bugreport(self, item_id: str, name: str | None) -> dict:
        with self._lock:
            item = _copy(self._read(check_id(item_id)))
            item["bugreport"] = name
            self._write(item)
            return _copy(item)

    def toggle_vote(self, item_id: str, user) -> dict:
        user = self._require_user(user)
        key = user_key(user)
        with self._lock:
            item = _copy(self._read(check_id(item_id)))
            votes = [v for v in item["votes"] if user_key(v) != key]
            if len(votes) == len(item["votes"]):
                votes.append(user)
            item["votes"] = votes
            self._write(item)
            return _copy(item)

    def add_comment(self, item_id: str, user, text, now: datetime | None = None) -> dict:
        user = self._require_user(user)
        text = clean_text(text) if isinstance(text, str) else ""
        if not text:
            raise FeedbackError("invalid_comment", "Komentář je prázdný.", 400)
        if len(text) > MAX_COMMENT:
            raise FeedbackError("invalid_comment", "Komentář je moc dlouhý (max %d znaků)." % MAX_COMMENT, 400)
        with self._lock:
            item = _copy(self._read(check_id(item_id)))
            if len(item["comments"]) >= MAX_COMMENTS:
                raise FeedbackError("too_many_comments", "Položka má už %d komentářů (víc nejde)." % MAX_COMMENTS, 400)
            item["comments"].append({"id": "c%d-%s" % (len(item["comments"]) + 1, secrets.token_hex(2)),
                                     "author": user, "text": text, "at": now_iso(now)})
            self._write(item)
            return _copy(item)

    def set_status(self, item_id: str, user, status, note=None, now: datetime | None = None) -> dict:
        user = self._require_user(user)
        if status not in STATUSES:
            raise FeedbackError("invalid_status", "Neplatný stav (new | in_progress | done | rejected).", 400)
        if note is None:
            note = ""
        if not isinstance(note, str):
            raise FeedbackError("invalid_note", "Poznámka musí být text.", 400)
        note = clean_text(note)
        if len(note) > MAX_NOTE:
            raise FeedbackError("invalid_note", "Poznámka je moc dlouhá (max %d znaků)." % MAX_NOTE, 400)
        with self._lock:
            item = _copy(self._read(check_id(item_id)))
            item["status"] = status
            item["status_history"].append({"status": status, "by": user, "at": now_iso(now), "note": note})
            self._write(item)
            return _copy(item)


# ------------------------------------------------------------------ helpers
def _copy(item: dict) -> dict:
    return json.loads(json.dumps(item))


def _normalize(item: dict) -> dict:
    """Fill missing keys of an item read from disk (hand-edited / older files)."""
    item.setdefault("kind", "idea")
    item.setdefault("title", "")
    item.setdefault("description", "")
    item["author"] = clean_user(item.get("author"))
    item.setdefault("created_at", "")
    if item.get("status") not in STATUSES:
        item["status"] = "new"
    for k in ("status_history", "votes", "comments"):
        if not isinstance(item.get(k), list):
            item[k] = []
    # people as {"name", "email"} (older files: {"name", "team"} -> the team is dropped)
    item["votes"] = [u for u in (clean_user(v) for v in item["votes"]) if u]
    for c in item["comments"]:
        if isinstance(c, dict):
            c["author"] = clean_user(c.get("author"))
    for h in item["status_history"]:
        if isinstance(h, dict):
            h["by"] = clean_user(h.get("by"))
    item.setdefault("bugreport", None)
    return item


def summary(item: dict, voter_key: str | None = None) -> dict:
    desc = item.get("description") or ""
    excerpt = desc if len(desc) <= EXCERPT else desc[: EXCERPT - 1].rstrip() + "…"
    return {"id": item["id"], "kind": item["kind"], "title": item["title"], "description_excerpt": excerpt,
            "author": item.get("author"), "created_at": item.get("created_at"), "status": item["status"],
            "votes": len(item["votes"]), "voted": bool(voter_key) and any(user_key(v) == voter_key for v in item["votes"]),
            "comments": len(item["comments"]), "bugreport": bool(item.get("bugreport"))}


def with_voted(item: dict, user: dict | None) -> dict:
    key = user_key(clean_user(user))
    out = dict(item)
    out["voted"] = bool(key) and any(user_key(v) == key for v in item.get("votes") or [])
    return out
