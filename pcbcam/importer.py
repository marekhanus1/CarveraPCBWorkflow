"""Import of fabrication outputs: safe ZIP extraction and automatic layer roles (pure Python).

`extract_zip()` unpacks an uploaded archive (zip-slip, symlinks, absolute paths and size bombs
are refused with `ImportProblem`). `classify()` looks at a set of files (KiCad / other CAD
fabrication outputs, possibly several boards) and says which file is the front copper, back
copper, outline and drill file(s) of each board, which files are ignored and why.

Role detection order for every file:
  1. Gerber X2 attribute TF.FileFunction (`%TF.FileFunction,...*%` or KiCad's
     `G04 #@! TF.FileFunction,...*`),
  2. Excellon header: X2 attributes (`; #@! TF.FileFunction,Plated|NonPlated|MixedPlating`) or
     a `;TYPE=PLATED|NON_PLATED` comment,
  3. the file name (KiCad suffixes -F_Cu, -B_Cu, -Edge_Cuts, -PTH.drl, -NPTH.drl; Protel
     extensions .gtl/.gbl/.gko/.gm1/.drl/.xln/.txt ...),
  4. content sniffing (Excellon M48 header, Gerber %FS).
Before all that, files whose extension is never CAM input (`NON_CAM_SUFFIXES`: 3D models, KiCad
project files, PDFs, pictures, BOM / position files, nested archives ...) are ignored by name with
a short reason and no message; `extract_zip()` does not even unpack them.

Boards are grouped by the KiCad project prefix (file name before -F_Cu etc., else TF.ProjectId)
and, when the same prefix appears in several folders with clashing roles, by folder.
"""

from __future__ import annotations

import os
import re
import stat
import zipfile
from pathlib import Path, PurePosixPath

from .excellon import drill_file_kind

# ---- errors -------------------------------------------------------------------------------


class ImportProblem(ValueError):
    """The uploaded archive / files cannot be imported (Czech message for the user)."""


ImportError_ = ImportProblem  # alias used by callers

# ---- safe ZIP extraction -------------------------------------------------------------------

_JUNK_DIRS = {"__macosx", ".git", ".svn", "__pycache__"}
_JUNK_FILES = {"thumbs.db", "desktop.ini", ".ds_store"}
MAX_RATIO = 200  # compressed -> uncompressed ratio above which a member is treated as a bomb


def _is_junk(parts) -> bool:
    for p in parts:
        if p.lower() in _JUNK_DIRS or p.startswith("."):
            return True
    return bool(parts) and parts[-1].lower() in _JUNK_FILES


MAX_ENTRIES_FACTOR = 20  # entries (incl. skipped non-CAM files) allowed = max_files * this


def extract_zip(zip_path, dest_dir, *, max_files: int = 200, max_total_bytes: int = 50 * 1024 * 1024,
                skipped: list | None = None) -> list[Path]:
    """Extract `zip_path` into `dest_dir` and return the extracted files (sorted).

    Refuses (ImportProblem) archives with absolute paths, `..` components, symlinks, encrypted
    members, more than `max_files` files or more than `max_total_bytes` uncompressed (checked
    both from the directory and while writing, so a lying header does not help). __MACOSX,
    hidden files/folders and Thumbs.db are skipped silently. Directory structure is kept.

    Members that are obviously not CAM files by name (`NON_CAM_SUFFIXES`: 3D models, KiCad
    project files, PDFs, pictures, BOM / position files, nested archives ...) are not extracted
    at all and do not count against `max_files` / `max_total_bytes` (the path checks above still
    apply to them). When `skipped` is a list, one {"name": path in the ZIP, "size": bytes,
    "reason_key", "reason": Czech text} is appended to it for each such member; pass it on to
    `classify(..., skipped=...)` to show them among the ignored files."""
    dest = Path(dest_dir).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    try:
        zf = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile:
        raise ImportProblem("Soubor není platný ZIP archiv (nebo je poškozený).") from None
    except OSError as e:
        raise ImportProblem(f"ZIP archiv nelze otevřít: {e}") from None
    out: list[Path] = []
    with zf:
        members, not_cam = [], []
        infos = zf.infolist()
        if len(infos) > max_files * MAX_ENTRIES_FACTOR:
            raise ImportProblem(f"ZIP obsahuje příliš mnoho souborů ({len(infos)}). "
                                f"Zabal jen výrobní výstupy (Gerbery a vrtání).")
        for info in infos:
            name = info.filename.replace("\\", "/")
            if info.is_dir() or name.endswith("/"):
                continue
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode):
                raise ImportProblem(f"ZIP obsahuje symbolický odkaz {name!r} – takový archiv nelze nahrát.")
            if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
                raise ImportProblem(f"ZIP obsahuje soubor s absolutní cestou {name!r} – archiv odmítnut.")
            parts = [p for p in PurePosixPath(name).parts if p not in ("", ".")]
            if any(p == ".." for p in parts):
                raise ImportProblem(f"ZIP obsahuje cestu mimo archiv {name!r} – archiv odmítnut.")
            if not parts or _is_junk(parts):
                continue
            key = non_cam_reason(parts[-1])
            if key:  # 3D model, KiCad project, PDF ... – listed, never written to disk
                not_cam.append({"name": "/".join(parts), "size": info.file_size, "reason_key": key,
                                "reason": IGNORE_REASONS.get(key, key)})
                continue
            if info.flag_bits & 0x1:
                raise ImportProblem("ZIP je zaheslovaný – nahraj nezaheslovaný archiv.")
            members.append((info, parts))
        if len(members) > max_files:
            raise ImportProblem(f"ZIP obsahuje příliš mnoho souborů ({len(members)}, max. {max_files}). "
                                f"Zabal jen výrobní výstupy (Gerbery a vrtání).")
        total = sum(i.file_size for i, _ in members)
        if total > max_total_bytes:
            raise ImportProblem(f"ZIP je po rozbalení příliš velký ({total / 1048576:.1f} MB, "
                                f"max. {max_total_bytes / 1048576:.0f} MB).")
        for info, _ in members:
            if info.compress_size and info.file_size / info.compress_size > MAX_RATIO and info.file_size > 1024 * 1024:
                raise ImportProblem(f"ZIP obsahuje podezřele silně komprimovaný soubor {info.filename!r} "
                                    f"(zip bomba?) – archiv odmítnut.")
        written = 0
        for info, parts in members:
            target = dest.joinpath(*parts).resolve()
            if dest != target and dest not in target.parents:
                raise ImportProblem(f"ZIP obsahuje cestu mimo archiv {info.filename!r} – archiv odmítnut.")
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                with zf.open(info) as src, open(target, "wb") as dst:
                    while chunk := src.read(65536):
                        written += len(chunk)
                        if written > max_total_bytes:
                            raise ImportProblem(f"ZIP je po rozbalení příliš velký (víc než "
                                                f"{max_total_bytes / 1048576:.0f} MB).")
                        dst.write(chunk)
            except ImportProblem:
                raise
            except (zipfile.BadZipFile, RuntimeError, OSError, EOFError, NotImplementedError) as e:
                raise ImportProblem(f"Soubor {info.filename!r} v ZIPu nelze rozbalit ({e}).") from None
            out.append(target)
    if skipped is not None:
        skipped.extend(sorted(not_cam, key=lambda d: d["name"]))
    return sorted(out)


# ---- role detection ------------------------------------------------------------------------

_HEAD_BYTES = 65536

# file-name rules: (regex on the lower-case file name, role or ignore reason key)
_NAME_RULES = [
    (r"(?:^|[-_.])[fb][._]mask(?:\.|$)|\.g[tb]s$|\.st[cs]$|soldermask|solder[-_.]?mask", "ign:mask"),
    (r"(?:^|[-_.])[fb][._]silk(?:s|screen)?(?:\.|$)|\.g[tb]o$|\.pl[cs]$|silk", "ign:silk"),
    (r"(?:^|[-_.])[fb][._]paste(?:\.|$)|\.g[tb]p$|\.cr[cs]$|paste", "ign:paste"),
    (r"(?:^|[-_.])(?:[fb][._](?:fab|crtyd|courtyard|adhesive|adhes)|user[._]\w+|dwgs[._]user|cmts[._]user|"
     r"eco\d[._]user|margin)(?:\.|$)|\.gd\d$|\.gg\d$", "ign:fab"),
    (r"(?:^|[-_.])(?:n?pth[-_.])?drl[-_.]map\.|(?:^|[-_.])drill[-_.]?map", "ign:drillmap"),
    # KiCad / generic layer names
    (r"(?:^|[-_.])f[._]cu(?:\.|$)|\.gtl$|\.cmp$|(?:^|[-_.])(?:top|front)[-_.]?(?:copper|layer|cu)?\.(?:gbr|ger|art|pho)$"
     r"|(?:^|[-_.])copper[-_.]?top\.(?:gbr|ger)$", "front"),
    (r"(?:^|[-_.])b[._]cu(?:\.|$)|\.gbl$|\.sol$|(?:^|[-_.])(?:bottom|bot|back)[-_.]?(?:copper|layer|cu)?\.(?:gbr|ger|art|pho)$"
     r"|(?:^|[-_.])copper[-_.]?bottom\.(?:gbr|ger)$", "back"),
    (r"(?:^|[-_.])in\d+[._]cu(?:\.|$)|\.g\d+l?$|\.gp\d+$", "ign:inner"),
    (r"edge[._]cuts|\.gko$|\.gm\d*$|\.gml$|\.dim$|(?:^|[-_.])(?:board[-_.]?)?outline\.(?:gbr|ger)$"
     r"|(?:^|[-_.])profile\.(?:gbr|ger)$|(?:^|[-_.])mill(?:ing)?\.(?:gbr|ger)$", "outline"),
]
_NAME_RULES = [(re.compile(rx, re.I), role) for rx, role in _NAME_RULES]

# Extensions that are never CAM input (Gerber / Excellon) -> ignore reason key. Files with these
# extensions are recognised by name alone: extract_zip() does not even unpack them (a 40 MB STEP
# model must not make a normal KiCad project ZIP fail) and classify() lists them as ignored with a
# short, friendly reason. Deliberately NOT here: .txt / .nc / .tap / .drl / .xln / .gbr / .ger /
# Protel extensions (.gtl, .g1 ...) and files without extension – those can be Gerber/Excellon.
_IGNORE_EXT = {
    # 3D models / mechanical CAD
    ".step": "3d", ".stp": "3d", ".wrl": "3d", ".vrml": "3d", ".stl": "3d", ".3mf": "3d", ".obj": "3d",
    ".iges": "3d", ".igs": "3d", ".x_t": "3d", ".fcstd": "3d", ".f3d": "3d", ".f3z": "3d", ".glb": "3d",
    ".gltf": "3d", ".u3d": "3d",
    # KiCad (and other EDA) project / source files
    ".kicad_pcb": "source", ".kicad_sch": "source", ".kicad_pro": "source", ".kicad_prl": "source",
    ".kicad_dru": "source", ".kicad_wks": "source", ".kicad_jobset": "source", ".pro": "source",
    ".sch": "source", ".brd": "source", ".dsn": "source", ".ses": "source",
    ".kicad_sym": "library", ".kicad_mod": "library", ".lib": "library", ".dcm": "library",
    # documentation / pictures
    ".pdf": "doc", ".png": "doc", ".jpg": "doc", ".jpeg": "doc", ".gif": "doc", ".bmp": "doc", ".webp": "doc",
    ".tif": "doc", ".tiff": "doc", ".svg": "doc", ".ps": "doc", ".eps": "doc", ".md": "doc", ".rst": "doc",
    ".html": "doc", ".htm": "doc", ".doc": "doc", ".docx": "doc", ".odt": "doc", ".rtf": "doc", ".log": "doc",
    ".dxf": "dxf",
    # BOM / pick-and-place
    ".csv": "pos", ".pos": "pos", ".xls": "pos", ".xlsx": "pos", ".ods": "pos", ".xml": "pos",
    # fabrication side files
    ".gbrjob": "job", ".json": "job", ".rpt": "report", ".ipc": "netlist", ".d356": "netlist",
    ".net": "netlist",
    # archives, backups, G-code
    ".zip": "archive", ".7z": "archive", ".rar": "archive", ".tar": "archive", ".gz": "archive",
    ".tgz": "archive", ".bz2": "archive", ".xz": "archive",
    ".bak": "backup", ".lck": "backup", ".orig": "backup", ".tmp": "backup",
    ".ngc": "gcode", ".gcode": "gcode",
}

# Public, sorted: the web client mirrors this list to pre-filter uploads.
NON_CAM_SUFFIXES: tuple[str, ...] = tuple(sorted(_IGNORE_EXT))

# KiCad project files without an extension
_SOURCE_NAMES = {"fp-info-cache", "fp-lib-table", "sym-lib-table", "design-block-lib-table"}

# file names (without extension, lower case) that are documentation even when they are .txt / bare
_DOC_STEMS = {"readme", "read_me", "read-me", "license", "licence", "copying", "changelog", "notes",
              "poznamky", "poznámky", "authors", "info"}


def non_cam_reason(name: str) -> str | None:
    """Ignore reason key when the file name alone says it is not a CAM file (Gerber / Excellon),
    e.g. "3d" for model.step, "source" for board.kicad_pcb, "backup" for board.kicad_pcb-bak;
    otherwise None. The result is a key of IGNORE_REASONS."""
    base = PurePosixPath(str(name).replace("\\", "/")).name.lower()
    ext = os.path.splitext(base)[1]
    if ext in _IGNORE_EXT:
        return _IGNORE_EXT[ext]
    if base in _SOURCE_NAMES:
        return "source"
    if ext.endswith("-bak") or ext.endswith("~") or base.endswith("~") or base.startswith("_autosave-") \
            or base.startswith("~"):
        return "backup"
    return None


IGNORE_REASONS = {
    "inner": "vnitřní vrstva mědi – Carvera frézuje jen vnější vrstvy",
    "mask": "nepájivá maska – pro frézování se nepoužívá",
    "silk": "potisk – pro frézování se nepoužívá",
    "paste": "pájecí pasta (šablona) – pro frézování se nepoužívá",
    "fab": "dokumentační vrstva (Fab / Courtyard / User) – pro frézování se nepoužívá",
    "drillmap": "mapa vrtání (dokumentace) – vrtá se podle vrtacího souboru",
    "drill_gerber": "vrtání exportované jako Gerber – použij vrtací soubor Excellon (*.drl)",
    "job": "soubor úlohy (.gbrjob) – k frézování není potřeba",
    "pos": "soupiska / osazovací soubor – k frézování není potřeba",
    "report": "zpráva z KiCadu – k frézování není potřeba",
    "source": "projekt KiCadu – k frézování stačí Gerbery a vrtání",
    "library": "knihovna KiCadu – k frézování není potřeba",
    "doc": "dokumentace / obrázek – k frézování není potřeba",
    "dxf": "výkres DXF – k frézování není potřeba (obrys se bere z Gerberu Edge.Cuts)",
    "archive": "vnořený archiv – nerozbaluje se (Gerbery z něj nahraj zvlášť)",
    "3d": "3D model – k frézování není potřeba",
    "netlist": "netlist – k frézování není potřeba",
    "bom": "soupiska / osazovací soubor – k frézování není potřeba",
    "backup": "záloha / zámek editoru – k frézování není potřeba",
    "gcode": "G-code – nahraj ho jako obecný G-code job, ne jako desku",
    "hidden": "skrytý / systémový soubor",
    "empty": "prázdný soubor",
    "binary": "binární soubor – nejde o Gerber ani Excellon",
    "unknown_gerber": "Gerber bez rozpoznatelné vrstvy (chybí atribut TF.FileFunction a název nic neříká)",
    "unknown": "nerozpoznaný soubor",
    "other_layer": "jiná vrstva Gerber – pro frézování se nepoužívá",
}

_X2_RE = re.compile(r"(?:%TF\.?|G04\s*#@!\s*TF\.)(FileFunction|ProjectId)\s*,([^*%\n]*)", re.I)


def _read_head(path: Path) -> bytes | None:
    try:
        with open(path, "rb") as f:
            return f.read(_HEAD_BYTES)
    except OSError:
        return None


def _is_excellon_text(text: str) -> bool:
    lines = [l.strip().upper() for l in text.splitlines() if l.strip() and not l.strip().startswith(";")]
    if not lines:
        return False
    if lines[0].startswith("M48"):
        return True
    joined = "\n".join(lines[:60])
    return bool(re.search(r"^(METRIC|INCH)\b", joined, re.M) and re.search(r"^T\d+\S*C[\d.]+", joined, re.M))


def _is_gerber_text(text: str) -> bool:
    return "%FS" in text or "%MO" in text or bool(re.search(r"^G04[^\n]*\*\s*$", text, re.M))


def _x2_role(ff: list[str]) -> str | None:
    head = (ff[0] if ff else "").strip().lower()
    if head == "copper":
        side = (ff[2] if len(ff) > 2 else "").strip().lower()
        layer = (ff[1] if len(ff) > 1 else "").strip().upper()
        if side == "top" or (not side and layer == "L1"):
            return "front"
        if side == "bot":
            return "back"
        return "ign:inner"
    return {"profile": "outline", "soldermask": "ign:mask", "legend": "ign:silk", "paste": "ign:paste",
            "plated": "ign:drill_gerber", "nonplated": "ign:drill_gerber", "drillmap": "ign:drillmap",
            "assemblydrawing": "ign:fab", "fabricationdrawing": "ign:fab", "component": "ign:fab",
            "glue": "ign:fab", "keepout": "ign:fab", "other": "ign:other_layer",
            "arraydrawing": "ign:fab", "pads": "ign:fab", "carbonmask": "ign:mask",
            "goldmask": "ign:mask", "heatsinkmask": "ign:mask", "peelablemask": "ign:mask",
            "silvermask": "ign:mask", "tinmask": "ign:mask", "depthroute": "ign:fab",
            "vcut": "ign:fab", "viafill": "ign:fab", "drawing": "ign:fab"}.get(head, "ign:other_layer")


def _name_role(name: str) -> str | None:
    low = name.lower()
    for rx, role in _NAME_RULES:
        if rx.search(low):
            return role
    return None


def detect_file(path, name: str | None = None) -> dict:
    """Role of one file: {"role": "front"|"back"|"outline"|"drill"|None, "kind": drill kind,
    "reason": ignore reason key, "how": "x2"|"excellon"|"name"|"content", "project": TF.ProjectId}."""
    path = Path(path)
    name = name or path.name
    base = PurePosixPath(name.replace("\\", "/")).name
    res = {"role": None, "kind": None, "reason": None, "how": None, "project": None}
    if base.startswith(".") or base.lower() in _JUNK_FILES:
        res["reason"] = "hidden"
        return res
    ext = os.path.splitext(base)[1].lower()
    by_name = non_cam_reason(base)
    if by_name:  # 3D model, KiCad project, PDF, BOM ... – decided by name, content not read
        res["reason"] = by_name
        return res
    head = _read_head(path)
    if head is None or not head.strip():
        res["reason"] = "empty"
        return res
    if b"\0" in head[:4096]:
        res["reason"] = "binary"
        return res
    text = head.decode("utf-8", errors="replace")

    excellon = _is_excellon_text(text)
    gerber = not excellon and _is_gerber_text(text)
    if gerber:
        attrs = {m.group(1).lower(): [v.strip() for v in m.group(2).split(",")] for m in _X2_RE.finditer(text)}
        if attrs.get("projectid"):
            res["project"] = attrs["projectid"][0] or None
        if attrs.get("filefunction"):
            role = _x2_role(attrs["filefunction"])
            res["how"] = "x2"
        else:
            role = _name_role(base)
            res["how"] = "name"
            if role is None:
                res["reason"] = "unknown_gerber"
                return res
        if role.startswith("ign:"):
            res["reason"] = role[4:]
        else:
            res["role"] = role
        return res
    if excellon:
        res["role"] = "drill"
        res["kind"] = drill_file_kind(path, base)
        res["how"] = "excellon"
        return res
    # neither Gerber nor Excellon by content
    role = _name_role(base)
    if role and role.startswith("ign:"):
        res["reason"] = role[4:]
    elif ext == ".ngc" or ext == ".gcode" or re.search(r"^\s*G0?[0-3]\b", text, re.M | re.I) and ext in (".nc", ".tap"):
        res["reason"] = "gcode"
    elif os.path.splitext(base)[0].lower() in _DOC_STEMS:
        res["reason"] = "doc"
    else:
        res["reason"] = "unknown"
    return res


# ---- grouping into boards -------------------------------------------------------------------

_PREFIX_STRIP = [
    r"[-_.](?:f|b)[._](?:cu|mask|silks?|silkscreen|paste|fab|crtyd|courtyard|adhes|adhesive)$",
    r"[-_.]in\d+[._]cu$", r"[-_.]edge[._]cuts$", r"[-_.](?:user|dwgs|cmts|eco\d)[._]\w+$", r"[-_.]margin$",
    r"[-_.](?:n?pth)(?:[-_.]drl(?:[-_.]map)?)?$", r"[-_.]drl(?:[-_.]map)?$", r"[-_.]drill(?:[-_.]?map)?$",
    r"[-_.]job$", r"[-_.](?:all|top|bottom|front|back)[-_.]pos$",
    r"[-_.](?:top|bottom|bot|front|back)(?:[-_.]?(?:copper|layer|cu))?$", r"[-_.]copper[-_.]?(?:top|bottom)$",
    r"[-_.](?:board[-_.]?)?outline$", r"[-_.]profile$", r"[-_.](?:plated|non[-_]?plated|unplated)$",
]
_PREFIX_STRIP = [re.compile(rx, re.I) for rx in _PREFIX_STRIP]
_GENERIC_STEMS = {"f_cu", "b_cu", "edge_cuts", "pth", "npth", "drill", "drl", "top", "bottom", "outline",
                  "profile", "front", "back", "copper_top", "copper_bottom", "board", "gerber", "gerbers"}


def _project_prefix(name: str) -> str:
    base = PurePosixPath(name).name
    stem = base
    # strip one extension (".gbr", ".drl" ...); KiCad 5 "board-F.Cu.gbr" keeps "-F.Cu"
    stem = re.sub(r"\.[A-Za-z0-9]{1,8}$", "", stem)
    for rx in _PREFIX_STRIP:
        new = rx.sub("", stem)
        if new != stem:
            stem = new
            break
    if stem.lower() in _GENERIC_STEMS:
        return ""
    return stem


def _display(path: Path, original_names) -> str:
    if original_names:
        n = original_names.get(path) or original_names.get(str(path))
        if n:
            return str(n).replace("\\", "/")
    return path.name


def _expand(paths) -> list[Path]:
    out: list[Path] = []
    for p in paths:
        p = Path(p)
        if p.is_dir():
            for q in sorted(p.rglob("*")):
                rel = q.relative_to(p).parts
                if q.is_file() and not _is_junk(rel):
                    out.append(q)
        else:
            out.append(p)
    return out


ROLE_LABELS = {"front": "přední měď (F.Cu)", "back": "zadní měď (B.Cu)", "outline": "obrys (Edge.Cuts)",
               "drill": "vrtání"}


def classify(paths, *, original_names: dict | None = None, skipped: list | None = None) -> dict:
    """Assign roles to fabrication files and group them into boards (see module docstring).

    `paths` may contain directories (walked recursively). `original_names` maps a path to the
    name the user uploaded (may contain a relative folder, e.g. from a folder upload); it is
    used for detection by name, for grouping and in messages. `skipped` is the list filled by
    `extract_zip(..., skipped=...)` (non-CAM members that were not extracted); they are added to
    "ignored" with "path": None.

    Returns {"boards": [{"name", "files": {"front", "back", "outline", "drills": [{"path",
    "kind"}]}}], "ignored": [{"path", "name", "reason"}], "messages": [{"level", "code", "message"}]}.
    Non-CAM files (3D models, KiCad project, PDF, BOM ...) are only listed in "ignored" – they
    never produce a message."""
    files = _expand(paths)
    names: dict[Path, str] = {}
    rest = []
    for p in files:
        given = original_names and (original_names.get(p) or original_names.get(str(p)))
        if given:
            names[p] = str(given).replace("\\", "/").lstrip("/")
        else:
            rest.append(p)
    if rest:  # names relative to the common folder, so that subfolders separate boards
        try:
            common = Path(os.path.commonpath([str(p.parent) for p in rest]))
            for p in rest:
                names[p] = p.relative_to(common).as_posix()
        except ValueError:
            for p in rest:
                names[p] = p.name

    ignored = []
    messages: list[dict] = []
    seen_msgs = set()

    def msg(level, code, text):
        if text not in seen_msgs:
            seen_msgs.add(text)
            messages.append({"level": level, "code": code, "message": text})

    detected = []  # (path, display name, role, kind, project)
    for p in files:
        shown = names[p]
        info = detect_file(p, shown)
        if info["role"] is None:
            reason_key = info["reason"] or "unknown"
            ignored.append({"path": p, "name": shown, "reason": IGNORE_REASONS.get(reason_key, reason_key)})
            if reason_key == "unknown_gerber":
                msg("warning", "import_unknown_layer",
                    f"Soubor {shown} je Gerber, ale nepodařilo se poznat, o jakou vrstvu jde (bez atributu "
                    f"TF.FileFunction a s neobvyklým názvem) – ignoruji ho. Exportuj Gerbery z KiCadu se "
                    f"zapnutými atributy X2, nebo soubor přejmenuj (např. deska-F_Cu.gbr).")
            elif reason_key == "drill_gerber":
                msg("warning", "import_drill_gerber",
                    f"Soubor {shown} je vrtání exportované jako Gerber – ignoruji ho. V KiCadu exportuj vrtání "
                    f"přes Výrobní výstupy → Vrtací soubory ve formátu Excellon.")
            continue
        folder = str(PurePosixPath(shown).parent)
        detected.append({"path": p, "name": shown, "role": info["role"], "kind": info["kind"],
                         "project": info["project"], "folder": "" if folder == "." else folder,
                         "prefix": _project_prefix(shown)})

    for sk in skipped or []:
        key = sk.get("reason_key") or "unknown"
        ignored.append({"path": None, "name": str(sk.get("name") or ""),
                        "reason": sk.get("reason") or IGNORE_REASONS.get(key, key)})

    # KiCad Gerbers carry TF.ProjectId: use it as the prefix when the file name has none
    for d in detected:
        if not d["prefix"] and d["project"]:
            d["prefix"] = d["project"]

    # 1) group by prefix (case-insensitive); empty prefix -> by folder
    groups: dict[tuple, list] = {}
    for d in detected:
        key = ("p", d["prefix"].lower()) if d["prefix"] else ("f", d["folder"])
        groups.setdefault(key, []).append(d)

    # 2) a prefix used in several folders with clashing roles -> split by folder
    final: dict[tuple, list] = {}
    for key, items in groups.items():
        folders = {d["folder"] for d in items}
        if len(folders) > 1 and _has_clash(items):
            for d in items:
                final.setdefault(key + (d["folder"],), []).append(d)
        else:
            final[key] = items

    # 3) groups without any Gerber (e.g. drill file named differently) join the only board
    #    with copper/outline in the same folder (or the only such board at all)
    def has_gerber(items):
        return any(d["role"] != "drill" for d in items)

    for key in list(final):
        items = final[key]
        if has_gerber(items):
            continue
        folder = {d["folder"] for d in items}
        candidates = [k for k, v in final.items() if k != key and has_gerber(v)
                      and {d["folder"] for d in v} & folder]
        if len(candidates) != 1:
            candidates = [k for k, v in final.items() if k != key and has_gerber(v)]
        if len(candidates) == 1:
            final[candidates[0]].extend(items)
            del final[key]
    # orphan Gerber groups with only an outline / only copper and generic names in one folder
    # with exactly one other board are kept separate: two boards is the safer reading.

    boards = []
    used_names = set()
    for key, items in final.items():
        board_files = {"front": None, "back": None, "outline": None, "drills": []}
        prefix = next((d["prefix"] for d in items if d["prefix"]), "")
        folder = next((d["folder"] for d in items if d["folder"]), "")
        name = prefix or (PurePosixPath(folder).name if folder else "") or "deska"
        if name in used_names and folder:
            name = f"{folder}/{name}"
        base_name, n = name, 2
        while name in used_names:
            name = f"{base_name} ({n})"
            n += 1
        used_names.add(name)
        label = f"Deska {name}: " if len(final) > 1 else ""
        by_role: dict[str, list] = {}
        for d in items:
            by_role.setdefault(d["role"], []).append(d)
        for role in ("front", "back", "outline"):
            lst = by_role.get(role, [])
            if lst:
                board_files[role] = lst[0]["path"]
            if len(lst) > 1:
                msg("error", "import_duplicate_role",
                    f"{label}{ROLE_LABELS[role].capitalize()} je ve více souborech: "
                    f"{', '.join(d['name'] for d in lst)}. Nech jen jeden (zbytek smaž ze ZIPu nebo složky).")
        drills = by_role.get("drill", [])
        by_kind: dict[str, list] = {}
        for d in drills:
            by_kind.setdefault(d["kind"], []).append(d)
        clash = [lst for k, lst in by_kind.items() if len(lst) > 1]
        if by_kind.get("mixed") and len(drills) > 1:
            clash = [drills]
        for lst in clash:
            msg("error", "import_duplicate_role",
                f"{label}Vrtání je ve více souborech stejného druhu: {', '.join(d['name'] for d in lst)}. "
                f"Nech jeden soubor PTH a jeden NPTH, nebo jeden společný (PTH a NPTH v jednom souboru).")
        order = {"pth": 0, "mixed": 1, "npth": 2}
        board_files["drills"] = [{"path": d["path"], "kind": d["kind"]}
                                 for d in sorted(drills, key=lambda d: (order.get(d["kind"], 3), d["name"]))]
        if board_files["front"] is None:
            if board_files["back"] is not None:
                msg("warning", "import_front_missing",
                    f"{label}Chybí přední měď (F.Cu) – nalezena jen zadní měď (B.Cu). Spoje se budou frézovat "
                    f"jen ze zadní strany; zkontroluj, že je to záměr.")
            else:
                msg("warning", "import_front_missing",
                    f"{label}Chybí přední měď (F.Cu). Exportuj v KiCadu (Soubor → Výrobní výstupy → Gerbery) "
                    f"vrstvu F.Cu.")
        if board_files["outline"] is None:
            msg("warning", "import_outline_missing",
                f"{label}Chybí obrys desky (Edge.Cuts) – deska se nevyřízne a počátek se určí z mědi a děr. "
                f"Exportuj i vrstvu Edge.Cuts.")
        if not drills:
            msg("info", "import_no_drill", f"{label}Žádný vrtací soubor – deska se nebude vrtat.")
        elif {d["kind"] for d in drills} == {"pth"}:
            msg("info", "import_npth_missing",
                f"{label}Nalezeno jen vrtání PTH – pokud má deska nepokovené (montážní) díry, přidej i "
                f"soubor *-NPTH.drl.")
        if board_files["back"] is not None and board_files["front"] is not None:
            msg("info", "import_double_sided", f"{label}Nalezena přední i zadní měď – oboustranná deska.")
        boards.append({"name": name, "files": board_files})

    if not boards:
        msg("error", "import_no_board",
            "Mezi soubory není žádná vrstva mědi, obrys ani vrtání. Nahraj výrobní výstupy z KiCadu "
            "(Gerbery F.Cu, Edge.Cuts a vrtací soubory .drl), případně celý ZIP s nimi.")
    elif len(boards) > 1:
        msg("info", "import_multiple_boards",
            f"Nalezeno {len(boards)} desek: {', '.join(b['name'] for b in boards)}.")
    return {"boards": boards, "ignored": ignored, "messages": messages}


def _has_clash(items) -> bool:
    seen = {}
    for d in items:
        key = d["role"] if d["role"] != "drill" else ("drill", d["kind"])
        if key in seen:
            return True
        seen[key] = True
    return False
