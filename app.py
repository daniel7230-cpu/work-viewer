"""업무 대시보드. Python 기본 기능만 사용하며 pip 설치가 필요 없습니다.

이 PC에서만 접속되는 작은 서버(127.0.0.1)를 켜고 브라우저로 화면을 보여 줍니다.
저장 내용은 프로그램 폴더 밖(%LOCALAPPDATA%\\WorkDashboard)에 두므로,
업데이트할 때는 프로그램 폴더를 통째로 바꿔도 됩니다.
"""
import contextlib
import base64
import io
import zipfile
import ctypes
import hashlib
import html
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
import unicodedata
import urllib.parse
import urllib.request
import webbrowser
import winreg
from ctypes import wintypes
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE = Path(__file__).resolve().parent
LOCAL = os.environ.get("LOCALAPPDATA")
DATA = Path(LOCAL) / "WorkDashboardOps" if LOCAL else BASE / "data"
# 켜져 있는 프로그램이 지금 파일과 같은 버전인지 구분하는 값


def build_id():
    digest = hashlib.sha256(Path(__file__).read_bytes())
    try:
        digest.update(Path(__file__).with_name("index.html").read_bytes())
    except OSError:
        pass
    return digest.hexdigest()[:12]


VERSION = build_id()
PAGE_CACHE = {}
PORT = 8778
SESSION = secrets.token_urlsafe(24)  # 다른 웹사이트가 이 서버를 조작하지 못하게 하는 값
LOCK = threading.RLock()
MIRROR_LOCK = threading.Lock()

SHORTCUTS = {"folder": "폴더", "file": "파일", "note": "메모", "site": "웹사이트"}   # 메모는 화면에 없음
# 하단에 등록해 바로 여는 문서
FILE_TYPES = (".xlsx", ".xls", ".xlsm", ".xlsb", ".csv", ".pptx", ".ppt", ".pptm", ".ppsx", ".pdf")
UNDO_LIMIT = 50
BACKUP_KEEP = 30
BACKUP_WARNING = ""


class AppError(Exception):
    """화면에 그대로 보여 줄 안내 문구. status 는 오류 구분 값."""
    status = None

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------- 설정
def migrate():
    """이전 버전이 프로그램 폴더의 data 에 저장한 내용을 처음 한 번 복사. 원본은 남겨 둠."""
    old = BASE / "data"
    marks = ("dashboard.db", "token.bin", "config.json")
    if old == DATA or not old.is_dir() or any((DATA / name).exists() for name in marks):
        return False
    if not any((old / name).exists() for name in marks):
        return False
    DATA.mkdir(parents=True, exist_ok=True)
    # dashboard.db 를 마지막에 복사해, 중간에 끊기면 다음 실행 때 다시 시도
    for item in sorted(old.iterdir(), key=lambda p: p.name == "dashboard.db"):
        if item.is_dir():
            shutil.copytree(item, DATA / item.name, dirs_exist_ok=True)
        else:
            shutil.copy2(item, DATA / item.name)
    return True


def default_config():
    return {
        "task_lists": None,   # None = 목록 이름으로 기본 선택
        "event_lists": None,
        "fu_list": None,      # 자료 접수와 연동할 목록. None = 이름이 F/U인 목록, "" = 연동 안 함
        "request_root": r"%USERPROFILE%\Documents\자료접수",
        "backup_dir": "",
        "sync_on": False,     # 할 일·일정을 일정앱과 맞출지
        "sync_task_list": "✅Todo", "sync_event_list": "📅일정", "sync_at": "", "sync_note": "",
        "equip_sync": False,  # 장비 일정을 일정앱과 맞출지
        "sync_request_on": False,            # 자료 접수 현황(요청 이름·기한·업체 이름·접수 여부만)을 일정앱과 맞출지
        "sync_request_list": "📥자료접수",
        "hidden_events": [],                 # 대시보드에서만 안 보이게 한 일정 번호 (일정앱·삼성캘린더에는 그대로)
        "equip_list": None,   # 장비 일정을 올릴 목록. None = 이름이 🗓기자재 일정인 목록
        "equip_days": 30,     # 며칠 뒤 일정까지 새로 등록할지. 0 = 전체
        "issue_list": None,   # 이슈와 연동할 목록. None = 이름이 이슈/Issue인 목록
        "meeting_list": None, # 회의록과 연동할 목록. None = 이름이 회의록인 목록
        "action_list": None,  # 액션을 올릴 할 일 목록. None = Todo 목록, "" = 올리지 않음
        "view_uploaded": "",  # 태블릿 보기용으로 마지막에 올린 시각
        "view_auto": True,    # 한 번 올린 뒤에는 바뀐 내용을 자동으로 올림
        "view_hash": "",      # 마지막에 올린 내용의 지문. 같으면 다시 올리지 않음
        "browser": "",        # 대시보드를 열 브라우저. "" = 자동(삼성 우선), "default" = 윈도우 기본, 그 밖 = 파일 경로
    }


def load_config():
    path = DATA / "config.json"
    config = default_config()
    if path.exists():
        try:
            config.update(json.loads(path.read_text(encoding="utf-8-sig")))
        except (ValueError, TypeError):
            os.replace(path, DATA / "config.broken.json")
    return config


def save_config(config):
    DATA.mkdir(parents=True, exist_ok=True)
    tmp = DATA / "config.tmp"
    tmp.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, DATA / "config.json")


class _Blob(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("pb", ctypes.POINTER(ctypes.c_char))]


# ---------------------------------------------------------------- 저장소
def now_text():
    return datetime.now().isoformat(timespec="seconds")


def dumps(value):
    return json.dumps(value, ensure_ascii=False)


def read_item(db, kind, item_id):
    row = db.execute("SELECT data FROM item WHERE kind=? AND id=?", (kind, item_id)).fetchone()
    return filled(kind, json.loads(row[0])) if row else None


def filled(kind, data):
    """나중에 생긴 칸이 없는 예전 자료는 빈칸으로 채워 읽습니다."""
    if kind == "equip":
        return {"qty": "", "av": "", "tc": "", "batch": "", "tags": "", **data}
    if kind == "safety":   # 구분이 생기기 전의 기록은 모두 안전. past = 다른 구분에서 쓰던 번호
        return {"files": [], "group": "safety", "past": [], "loss": [], **data}
    if kind == "diary":
        return {"files": [], **data}
    if kind == "issue":
        return {"files": [], "loss": [], "no": 0, "occurred": str(data.get("created", ""))[:10], **data}
    return data


def write_item(db, kind, item_id, data):
    db.execute("INSERT OR REPLACE INTO stamp(kind,id,at) VALUES(?,?,?)", (kind, item_id, now_text()))
    if data is None:
        db.execute("DELETE FROM item WHERE kind=? AND id=?", (kind, item_id))
    else:
        db.execute("INSERT OR REPLACE INTO item(kind,id,data) VALUES(?,?,?)", (kind, item_id, dumps(data)))


def all_items(db, kind):
    rows = db.execute("SELECT data FROM item WHERE kind=?", (kind,)).fetchall()
    return sorted((filled(kind, json.loads(r[0])) for r in rows), key=lambda i: (i.get("order", 0), i.get("created", "")))


RENAMED_KINDS = {"탱크": "Tank", "펌프": "Pump"}


def rename_kinds(db):
    """장비 종류 이름 바꾸기(한 번만). 되돌리기 목록도 함께 바꿔 예전 이름이 다시 생기지 않게 합니다."""
    def renamed(kind, data):
        if data and kind == "equip" and data.get("kind") in RENAMED_KINDS:
            return {**data, "kind": RENAMED_KINDS[data["kind"]]}
        if data and kind == "equipmeta" and "kinds" in data:
            return {**data, "kinds": list(dict.fromkeys(RENAMED_KINDS.get(k, k) for k in data["kinds"]))}
        return data

    done = []
    for kind in ("equip", "equipmeta"):
        for item_id, text in db.execute("SELECT id, data FROM item WHERE kind=?", (kind,)).fetchall():
            old = json.loads(text)
            new = renamed(kind, old)
            if new != old:
                write_item(db, kind, item_id, new)
                done.append([kind, item_id, old, new])
    for number, text in db.execute("SELECT n, changes FROM history").fetchall():
        old = json.loads(text)
        new = [[kind, item_id, renamed(kind, before), renamed(kind, after)] for kind, item_id, before, after in old]
        if new != old:
            db.execute("UPDATE history SET changes=? WHERE n=?", (dumps(new), number))
    if done:
        db.execute("INSERT INTO log(at,label,changes) VALUES(?,?,?)", (now_text(), "장비 종류 이름 바꿈", dumps(done)))


def reorder_floors(db):
    """RF 뒤에 붙어 있던 층(직접 추가한 4F 등)을 높이 순서 자리로 옮김(한 번만). 되돌리기 목록도 함께 바꿉니다."""
    def moved(data):
        return {**data, "floors": tidy_floors(data["floors"])} if data and "floors" in data else data

    done = []
    for item_id, text in db.execute("SELECT id, data FROM item WHERE kind='equipmeta'").fetchall():
        old = json.loads(text)
        new = moved(old)
        if new != old:
            write_item(db, "equipmeta", item_id, new)
            done.append(["equipmeta", item_id, old, new])
    for number, text in db.execute("SELECT n, changes FROM history").fetchall():
        old = json.loads(text)
        new = [[kind, item_id, moved(before), moved(after)] if kind == "equipmeta" else [kind, item_id, before, after]
               for kind, item_id, before, after in old]
        if new != old:
            db.execute("UPDATE history SET changes=? WHERE n=?", (dumps(new), number))
    if done:
        db.execute("INSERT INTO log(at,label,changes) VALUES(?,?,?)", (now_text(), "층 순서 바로잡음", dumps(done)))


def number_issues(db):
    """이슈에 번호 붙이기(한 번만). 지금 있는 이슈를 등록한 순서대로 1번부터 매기고,
    삭제한 것과 되돌리기 목록에만 남은 것은 그 뒤 번호를 씁니다. 되돌리기 목록에도 같은 번호를 넣습니다."""
    items = {item_id: json.loads(text) for item_id, text in db.execute("SELECT id, data FROM item WHERE kind='issue'").fetchall()}
    history = [(n, json.loads(text)) for n, text in db.execute("SELECT n, changes FROM history ORDER BY n").fetchall()]
    # 같은 시각에 등록한 것은 order 가 클수록 먼저 만든 것 (새 이슈는 맨 위에 놓음)
    order = dict.fromkeys(sorted(items, key=lambda i: (bool(items[i].get("deleted")), items[i].get("created", ""),
                                                       -items[i].get("order", 0))))
    for _, changes in history:
        order.update(dict.fromkeys(item_id for kind, item_id, _, _ in changes if kind == "issue"))
    numbers = {item_id: number for number, item_id in enumerate(order, 1)}

    def numbered(item_id, data):
        return {**data, "no": numbers[item_id]} if data and not data.get("no") else data

    done = []
    for item_id, old in items.items():
        new = numbered(item_id, old)
        if new != old:
            write_item(db, "issue", item_id, new)
            done.append(["issue", item_id, old, new])
    for number, old in history:
        new = [[kind, item_id, numbered(item_id, before), numbered(item_id, after)] if kind == "issue"
               else [kind, item_id, before, after] for kind, item_id, before, after in old]
        if new != old:
            db.execute("UPDATE history SET changes=? WHERE n=?", (dumps(new), number))
    if done:
        db.execute("INSERT INTO log(at,label,changes) VALUES(?,?,?)", (now_text(), "이슈에 번호 붙임", dumps(done)))


def seed(db):
    """처음 실행: 이전 버전의 바로가기가 있으면 가져오고, 없으면 다운로드 폴더를 넣음."""
    config = load_config()
    folders = config.get("folders", [{"id": "downloads", "name": "다운로드", "path": r"%USERPROFILE%\Downloads"}])
    for kind, items in (("folder", folders), ("note", config.get("notes", []))):
        for order, item in enumerate(items):
            write_item(db, kind, item["id"], {**item, "order": order})


@contextlib.contextmanager
def database():
    DATA.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DATA / "dashboard.db", timeout=10)
    try:
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS item(kind TEXT, id TEXT, data TEXT, PRIMARY KEY(kind,id))")
            db.execute("CREATE TABLE IF NOT EXISTS history(n INTEGER PRIMARY KEY AUTOINCREMENT,"
                       " label TEXT, changes TEXT, undone INTEGER DEFAULT 0)")
            db.execute("CREATE TABLE IF NOT EXISTS stamp(kind TEXT, id TEXT, at TEXT, PRIMARY KEY(kind,id))")
            # log 는 지우지 않는 전체 기록(백데이터)
            db.execute("CREATE TABLE IF NOT EXISTS log(n INTEGER PRIMARY KEY AUTOINCREMENT,"
                       " at TEXT, label TEXT, changes TEXT)")
            if db.execute("PRAGMA user_version").fetchone()[0] == 0:
                seed(db)
                db.execute("PRAGMA user_version=1")
            if db.execute("PRAGMA user_version").fetchone()[0] < 2:
                rename_kinds(db)
                db.execute("PRAGMA user_version=2")
            if db.execute("PRAGMA user_version").fetchone()[0] < 3:
                reorder_floors(db)
                db.execute("PRAGMA user_version=3")
            if db.execute("PRAGMA user_version").fetchone()[0] < 4:
                fold_notes(db)
                db.execute("PRAGMA user_version=4")
            if db.execute("PRAGMA user_version").fetchone()[0] < 5:
                number_issues(db)
                db.execute("PRAGMA user_version=5")
            if db.execute("PRAGMA user_version").fetchone()[0] < 6:
                date_progress(db)
                db.execute("PRAGMA user_version=6")
        yield db
    finally:
        db.close()


def date_progress(db):
    """예전 Task 는 진행 사항을 바꾼 때를 몰라서, 마지막으로 고친 때를 처음 값으로 둠."""
    for item_id, data in db.execute("SELECT id,data FROM item WHERE kind='bigtask'").fetchall():
        item = json.loads(data)
        if not item.get("progressAt"):
            row = db.execute("SELECT at FROM stamp WHERE kind='bigtask' AND id=?", (item_id,)).fetchone()
            item["progressAt"] = row[0] if row else item.get("created", "")
            db.execute("UPDATE item SET data=? WHERE kind='bigtask' AND id=?", (dumps(item), item_id))


def mirror_evidence(source, target):
    """아직 없는 증빙 파일만 복사. 복사한 쪽의 파일은 지우지 않음."""
    with MIRROR_LOCK:
        for path in source.rglob("*"):
            if path.is_file() and path.suffix != ".part":
                copy = target / path.relative_to(source)
                if not copy.exists() or copy.stat().st_size != path.stat().st_size:
                    copy.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, copy)


def copy_extra(source, folder):
    global BACKUP_WARNING
    try:
        target = Path(os.path.expandvars(folder))
        shutil.copy2(source, target / source.name)
        mirror_evidence(source.parent.parent / "evidence", target / "evidence")
        BACKUP_WARNING = ""
    except OSError:
        log_error()
        BACKUP_WARNING = "추가 백업 폴더에 저장하지 못했어요. 설정의 백업 폴더를 확인해 주세요."


def backup(db):
    """오늘 날짜 백업 파일을 최신 내용으로 갱신. 지난 날짜 파일은 30개까지 보관."""
    global BACKUP_WARNING
    try:
        folder = DATA / "backup"
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"dashboard-{date.today():%Y%m%d}.db"
        with contextlib.closing(sqlite3.connect(target)) as copy:
            db.backup(copy)
        for old in sorted(folder.glob("dashboard-*.db"))[:-BACKUP_KEEP]:
            old.unlink()
        extra = load_config()["backup_dir"]
        if extra:  # 네트워크 드라이브가 느려도 화면이 멈추지 않게 따로 복사
            threading.Thread(target=copy_extra, args=(target, extra), daemon=True).start()
        else:
            BACKUP_WARNING = ""
    except (OSError, sqlite3.Error):
        log_error()
        BACKUP_WARNING = f"자동 백업에 실패했어요. {DATA / 'dashboard.log'} 를 확인해 주세요."


def change(label, edit):
    """모든 수정은 여기를 거칩니다. 바뀐 내용을 되돌리기 목록과 전체 기록에 남깁니다."""
    with LOCK, database() as db:
        changes = []
        with db:
            def put(kind, item_id, data):
                before = read_item(db, kind, item_id)
                if before != data:
                    write_item(db, kind, item_id, data)
                    changes.append([kind, item_id, before, data])

            result = edit(db, put)
            if any(kind == "equip" for kind, *_ in changes):
                sync_fields(db, put)
            if changes:
                db.execute("DELETE FROM history WHERE undone=1")
                db.execute("INSERT INTO history(label,changes) VALUES(?,?)", (label, dumps(changes)))
                db.execute("DELETE FROM history WHERE n NOT IN (SELECT n FROM history ORDER BY n DESC LIMIT ?)",
                           (UNDO_LIMIT,))
                db.execute("INSERT INTO log(at,label,changes) VALUES(?,?,?)", (now_text(), label, dumps(changes)))
        if changes:
            backup(db)
        return result


def step(redo):
    with LOCK, database() as db:
        with db:
            order = "ASC" if redo else "DESC"
            row = db.execute(f"SELECT n,label,changes FROM history WHERE undone=? ORDER BY n {order} LIMIT 1",
                             (1 if redo else 0,)).fetchone()
            if not row:
                raise AppError("다시 할 작업이 없어요." if redo else "되돌릴 작업이 없어요.")
            number, label, changes = row[0], row[1], json.loads(row[2])
            applied = []
            for kind, item_id, before, after in (changes if redo else reversed(changes)):
                old, new = (before, after) if redo else (after, before)
                write_item(db, kind, item_id, new)
                applied.append([kind, item_id, old, new])
            db.execute("UPDATE history SET undone=? WHERE n=?", (0 if redo else 1, number))
            word = "다시 하기" if redo else "되돌리기"
            db.execute("INSERT INTO log(at,label,changes) VALUES(?,?,?)",
                       (now_text(), f"{word}: {label}", dumps(applied)))
        backup(db)
        return {"label": label}


def get_state():
    with LOCK, database() as db:
        requests = all_items(db, "request")
        undo = db.execute("SELECT label FROM history WHERE undone=0 ORDER BY n DESC LIMIT 1").fetchone()
        redo = db.execute("SELECT label FROM history WHERE undone=1 ORDER BY n ASC LIMIT 1").fetchone()
        config = load_config()
        return {
            "requests": [r for r in requests if not r.get("closed") and not r.get("deleted")],
            "closedCount": sum(1 for r in requests if r.get("closed") and not r.get("deleted")),
            "issues": [i for i in all_items(db, "issue") if not i.get("deleted")],
            "outbox": [],
            "dataDir": str(DATA),
            "file": all_items(db, "file"),
            "folder": all_items(db, "folder"),
            "note": all_items(db, "note"),
            "site": all_items(db, "site"),
            "group": all_items(db, "group"),
            "undo": undo[0] if undo else None,
            "redo": redo[0] if redo else None,
            "settings": {"requestRoot": config["request_root"], "backupDir": config["backup_dir"]},
            "warning": BACKUP_WARNING,
            "sync": sync_status(),
            "version": VERSION,
            "newFiles": build_id() != VERSION,
            "issueMeta": issue_choices(db),
            "lossRates": loss_rates(db),
            "safety": [r for r in all_items(db, "safety") if not r.get("deleted")],
            "equips": [r for r in all_items(db, "equip") if not r.get("deleted")],
            "equipMeta": sched_meta(db),
            "fieldTags": live_fields(db),
            "slabs": all_items(db, "slab"),
            "pins": all_items(db, "todaypin"),
            "oldModules": sum(1 for m in all_items(db, "module") if not m.get("deleted")),
            "notes": [n for n in all_items(db, "note_") if not n.get("deleted")],
            "diary": all_items(db, "diary"),
            "daylogs": sorted(all_items(db, "daylog"), key=lambda x: x["date"], reverse=True),
            "diaryMeta": diary_meta(db),
            "bigTasks": [bt_view(t) for t in all_items(db, "bigtask") if not t.get("deleted")],
            "btTodos": bt_todos(db),
            "pjtList": pjt_names(db),
            "noteTmpl": note_templates(db),
            "taskTmpl": task_templates(db),
            "alarm": alarm_data(db),
            "dayForm": day_form(db),
        }


# ---------------------------------------------------------------- 입력 확인
def clean_text(value, limit=200):
    return " ".join(str(value or "").split())[:limit]


def clean_date(value):
    value = str(value or "").strip()
    if value:
        try:
            value = date.fromisoformat(value).isoformat()
        except ValueError:
            raise AppError("날짜 형식이 올바르지 않아요.")
    return value


def clean_path(value):
    return str(value or "").strip().strip('"').strip()


def check_path(kind, raw):
    path = Path(os.path.expandvars(raw))
    if not path.is_absolute():
        raise AppError("전체 경로를 입력해 주세요. 예: C:\\업무\\보고서")
    if kind == "file":
        if not path.exists():
            raise AppError("파일을 찾을 수 없어요. 옮겼거나 이름을 바꿨다면 바로가기의 경로를 고쳐 주세요.")
        if not path.is_file() or path.suffix.lower() not in FILE_TYPES:
            raise AppError("엑셀·파워포인트·PDF 파일만 등록할 수 있어요. 파일 이름과 확장자까지 있는 경로를 넣어 주세요.")
    if kind == "folder" and not path.is_dir():
        raise AppError("폴더를 찾을 수 없어요. 경로를 확인해 주세요.")
    if kind == "note" and not (path.is_file() and path.suffix.lower() == ".md"):
        raise AppError(".md 노트 파일을 찾을 수 없어요. 파일의 전체 경로를 확인해 주세요.")
    return path


def clean_url(value):
    url = str(value or "").strip()
    if url and "://" not in url:
        url = "https://" + url
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc or any(c.isspace() for c in url):
        raise AppError("웹 주소를 확인해 주세요. 예: https://example.com")
    return url


def clean_names(values):
    names = []
    for value in values if isinstance(values, list) else []:
        name = clean_text(value, 100)
        if name and name not in names:
            names.append(name)
    return names


def next_order(db, kind, top=False):
    orders = [i.get("order", 0) for i in all_items(db, kind)]
    if not orders:
        return 0
    return min(orders) - 1 if top else max(orders) + 1


# ---------------------------------------------------------------- 바로가기, 업체 묶음, 순서
def save_shortcut(body):
    kind = body.get("kind")
    if kind not in SHORTCUTS:
        raise AppError("알 수 없는 항목이에요.")
    if kind == "site":
        field, value = "url", clean_url(body.get("url"))
        fallback = urllib.parse.urlsplit(value).netloc
    else:
        field, value = "path", clean_path(body.get("path"))
        path = check_path(kind, value)
        fallback = (path.stem if kind in ("note", "file") else path.name) or value
    item_id = str(body.get("id") or "")

    def edit(db, put):
        old = read_item(db, kind, item_id) if item_id else None
        if item_id and old is None:
            raise AppError("이미 삭제된 항목이에요.")
        new_id = item_id or secrets.token_hex(6)
        put(kind, new_id, {"id": new_id, "name": clean_text(body.get("name"), 60) or fallback, field: value,
                           "order": old.get("order", 0) if old else next_order(db, kind)})

    change(f"{SHORTCUTS[kind]} 바로가기 {'수정' if item_id else '추가'}", edit)
    return {}


def delete_item(body):
    kind, item_id = body.get("kind"), str(body.get("id") or "")
    if kind not in (*SHORTCUTS, "group", "request"):
        raise AppError("알 수 없는 항목이에요.")

    def edit(db, put):
        old = read_item(db, kind, item_id)
        if old is None:
            raise AppError("이미 삭제된 항목이에요.")
        # 자료 요청은 기록을 남기기 위해 표시만 함
        put(kind, item_id, {**old, "deleted": now_text()} if kind == "request" else None)

    change({"request": "자료 요청 삭제", "group": "업체 묶음 삭제"}.get(kind, "바로가기 삭제"), edit)
    return {}


def reorder(body):
    kind, ids = body.get("kind"), body.get("ids")
    if kind not in (*SHORTCUTS, "request", "bigtask") or not isinstance(ids, list):
        raise AppError("순서를 바꿀 수 없어요.")

    def edit(db, put):
        for order, item_id in enumerate(ids):
            old = read_item(db, kind, str(item_id))
            if old is not None:
                put(kind, str(item_id), {**old, "order": order})

    change("순서 변경", edit)
    return {}


def save_group(body):
    name, members = clean_text(body.get("name"), 40), clean_names(body.get("members"))
    if not name or not members:
        raise AppError("묶음 이름과 업체를 입력해 주세요.")
    item_id = str(body.get("id") or "")

    def edit(db, put):
        same = next((g for g in all_items(db, "group") if g["name"] == name), None)
        if item_id and same and same["id"] != item_id:
            raise AppError("같은 이름의 묶음이 이미 있어요.")
        old = read_item(db, "group", item_id) if item_id else same
        new_id = old["id"] if old else secrets.token_hex(6)
        put("group", new_id, {"id": new_id, "name": name, "members": members,
                              "order": old.get("order", 0) if old else next_order(db, "group")})

    change("업체 묶음 저장", edit)
    return {}


# ---------------------------------------------------------------- 자료 요청
def new_target(name):
    return {"id": secrets.token_hex(5), "name": name, "status": 0,
            "requestedAt": "", "receivedAt": "", "memo": ""}


def live_request(db, item_id):
    item = read_item(db, "request", str(item_id or ""))
    if item is None or item.get("deleted"):
        raise AppError("삭제됐거나 없는 요청이에요.")
    return item


def clean_task_id(value):
    value = str(value or "")
    if value and not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise AppError("할 일 정보가 올바르지 않아요.")
    return value


def unlink_task(db, put, task_id, keep):
    """할 일 하나는 자료 요청 하나에만 연결."""
    for other in all_items(db, "request"):
        if other["id"] != keep and task_id in other.get("tasks", []):
            put("request", other["id"], {**other, "tasks": [t for t in other["tasks"] if t != task_id]})


def attach_task(request_id, task_id):
    """대시보드에서 만든 후속 할 일을 그 요청에 연결."""
    with LOCK, database() as db:
        with db:
            item = read_item(db, "request", request_id)
            if item and task_id and task_id not in item.get("tasks", []):
                write_item(db, "request", request_id, {**item, "tasks": item.get("tasks", []) + [task_id]})


def make_request_folder(title):
    root = Path(os.path.expandvars(load_config()["request_root"]))
    if not root.is_absolute():
        raise AppError("설정의 '자료 저장 기본 위치'를 전체 경로로 입력해 주세요.")
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", title)[:60].strip(" .") or "자료요청"
    base = f"{date.today():%Y%m%d}_{safe}"
    try:
        root.mkdir(parents=True, exist_ok=True)
        for number in range(1, 100):
            path = root / (base if number == 1 else f"{base}_{number}")
            try:
                path.mkdir()
                return str(path)
            except FileExistsError:
                continue
    except OSError:
        raise AppError("저장 폴더를 만들지 못했어요. 설정의 '자료 저장 기본 위치'를 확인해 주세요.")
    raise AppError("같은 이름의 폴더가 너무 많아요.")


def save_request(body):
    title, names = clean_text(body.get("title")), clean_names(body.get("targets"))
    if not title:
        raise AppError("요청 이름을 입력해 주세요.")
    if not names:
        raise AppError("업체(대상)를 한 곳 이상 입력해 주세요.")
    due, memo = clean_date(body.get("due")), str(body.get("memo") or "").strip()[:1000]
    folder, item_id = clean_path(body.get("folder")), str(body.get("id") or "")
    task_id = "" if item_id else clean_task_id(body.get("taskId"))   # 이 할 일로 만든 요청

    bt = "" if item_id else str(body.get("bt") or "")   # 이 Task 에서 만든 요청

    def edit(db, put):
        if bt:
            live_bt(db, bt)
        old = live_request(db, item_id) if item_id else None
        path = folder
        if path and path != (old or {}).get("folder"):
            check_path("folder", path)
        if not path and body.get("makeFolder"):
            path = make_request_folder(title)
        existing = {t["name"]: t for t in old["targets"]} if old else {}
        new_id = item_id or secrets.token_hex(6)
        if task_id:
            unlink_task(db, put, task_id, new_id)
        put("request", new_id, {
            **(old or {"created": now_text(), "closed": "", "deleted": "",
                       "order": next_order(db, "request", top=True)}),
            "id": new_id, "title": title, "due": due, "memo": memo, "folder": path,
            "sync": bool(body.get("sync", (old or {}).get("sync", False))),
            "targets": [existing.get(n) or new_target(n) for n in names],
            **({"tasks": [task_id]} if task_id else {}),
            **({"bt": bt} if bt else {}),
        })
        return {"id": new_id}

    return change("자료 요청 수정" if item_id else "자료 요청 추가", edit)


def request_action(body):
    action = body.get("action")
    labels = {"duplicate": "자료 요청 복제", "extend": "기한 연장", "close": "자료 요청 마감",
              "folder": "저장 폴더 연결", "link": "할 일 연결 변경"}
    if action not in labels:
        raise AppError("알 수 없는 작업이에요.")

    def edit(db, put):
        item = live_request(db, body.get("id"))
        if action == "duplicate":
            new_id = secrets.token_hex(6)
            put("request", new_id, {**item, "id": new_id, "title": (item["title"] + " (복사)")[:200],
                                    "created": now_text(), "closed": "", "folder": "", "tasks": [], "rlink": None,
                                    "order": next_order(db, "request", top=True),
                                    "targets": [new_target(t["name"]) for t in item["targets"]]})
            return
        if action == "extend":
            days = 7 if body.get("days") == 7 else 1
            start = date.fromisoformat(item["due"]) if item["due"] else date.today()
            item["due"] = (start + timedelta(days=days)).isoformat()
        elif action == "close":
            item["closed"] = now_text()
        elif action == "link":
            task_id = clean_task_id(body.get("taskId"))
            if not task_id:
                raise AppError("할 일 정보가 올바르지 않아요.")
            tasks = [t for t in item.get("tasks", []) if t != task_id]
            if body.get("value"):
                unlink_task(db, put, task_id, item["id"])
                tasks.append(task_id)
            item["tasks"] = tasks
        elif not (item["folder"] and Path(os.path.expandvars(item["folder"])).is_dir()):
            item["folder"] = make_request_folder(item["title"])
        put("request", item["id"], item)

    change(labels[action], edit)
    return {}


def update_target(body):
    def edit(db, put):
        item = live_request(db, body.get("requestId"))
        target = next((t for t in item["targets"] if t["id"] == body.get("targetId")), None)
        if target is None:
            raise AppError("이미 빠진 업체예요.")
        if body.get("remove"):
            item["targets"].remove(target)
        if "status" in body:
            status = body["status"]
            if status not in (0, 1, 2, 3):
                raise AppError("알 수 없는 상태예요.")
            today = date.today().isoformat()
            target["status"] = status
            if status == 0:
                target["requestedAt"] = target["receivedAt"] = ""
            elif status == 1:
                target["requestedAt"] = target["requestedAt"] or today
                target["receivedAt"] = ""
            elif status == 2:
                target["receivedAt"] = target["receivedAt"] or today
        for key in ("requestedAt", "receivedAt"):
            if key in body:
                target[key] = clean_date(body[key])
        if "memo" in body:
            target["memo"] = clean_text(body["memo"], 500)
        put("request", item["id"], item)

    change("업체 빼기" if body.get("remove") else "업체 상태·정보 변경", edit)
    return {}


# ---------------------------------------------------------------- 열기
def launch(target):
    os.startfile(target)


def open_item(body):
    kind, item_id = body.get("kind"), str(body.get("id") or "")
    if kind == "data":
        DATA.mkdir(parents=True, exist_ok=True)
        launch(str(DATA))
        return {}
    source = {"file": "file", "fileFolder": "file", "folder": "folder", "note": "note", "noteFolder": "note", "request": "request"}.get(kind)
    if not source:
        raise AppError("알 수 없는 항목이에요.")
    with LOCK, database() as db:
        item = read_item(db, source, item_id)
    if item is None:
        raise AppError("등록되지 않은 항목이에요.")
    if kind == "request":
        if not item.get("folder"):
            raise AppError("연결된 저장 폴더가 없어요.")
        target = str(check_path("folder", item["folder"]))
    else:
        path = check_path(source, item["path"])
        if kind == "note":
            target = str(path)
        else:
            target = str(path.parent if kind in ("noteFolder", "fileFolder") else path)
    try:
        launch(target)
    except OSError:
        raise AppError("열지 못했어요. 이 파일을 여는 프로그램이 있는지 확인해 주세요.")
    return {}


def save_settings(body):
    root, extra = clean_path(body.get("requestRoot")), clean_path(body.get("backupDir"))
    if not root or not Path(os.path.expandvars(root)).is_absolute():
        raise AppError("자료 저장 기본 위치를 전체 경로로 입력해 주세요.")
    if extra:
        check_path("folder", extra)
    with LOCK:
        config = load_config()
        config.update(request_root=root, backup_dir=extra)
        save_config(config)
        with database() as db:
            backup(db)
    return {}


# ---------------------------------------------------------------- 대시보드를 열 브라우저
# 설정값  "" = 자동(삼성 브라우저가 있으면 그것, 없으면 윈도우 기본) · "default" = 윈도우 기본 · 그 밖 = 실행 파일이나 바로 가기 경로
BROWSER_KEY = r"SOFTWARE\Clients\StartMenuInternet"   # 윈도우가 설치된 브라우저를 적어 두는 곳
SAMSUNG_PLACE = r"Samsung\Internet\Application\samsunginternet.exe"


def command_path(command):
    """등록된 실행 명령에서 실행 파일 경로만."""
    command = os.path.expandvars(str(command or "").strip())
    if command.startswith('"'):
        return command[1:].split('"', 1)[0]
    found = re.match(r"(?i)^(.*?\.exe)(?:\s|$)", command)
    return found.group(1) if found else ""


def registry_browsers():
    """윈도우에 등록된 브라우저의 (이름, 실행 파일, 등록 이름)."""
    found = []
    for hive, view in ((winreg.HKEY_CURRENT_USER, 0), (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_64KEY),
                       (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_32KEY)):
        try:
            with winreg.OpenKey(hive, BROWSER_KEY, 0, winreg.KEY_READ | view) as base:
                for number in range(winreg.QueryInfoKey(base)[0]):
                    try:
                        key = winreg.EnumKey(base, number)
                        command = winreg.QueryValue(base, key + r"\shell\open\command")
                    except OSError:
                        continue
                    try:
                        name = winreg.QueryValue(base, key) or key
                    except OSError:
                        name = key
                    found.append((name, command_path(command), key))
        except OSError:
            continue
    return found


def browser_file(path):
    try:
        item = Path(path)
        return item.is_absolute() and item.suffix.lower() in (".exe", ".lnk") and item.is_file()
    except (OSError, ValueError):
        return False


def installed_browsers():
    found = list(registry_browsers())
    for variable in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):   # 등록 목록에 없을 때를 위한 설치 위치
        if os.environ.get(variable):
            found.append(("삼성 브라우저", os.path.join(os.environ[variable], SAMSUNG_PLACE), "samsung"))
    result, seen = [], set()
    for name, path, key in found:
        if path.lower() in seen or not browser_file(path) or Path(path).name.lower() == "iexplore.exe":
            continue
        seen.add(path.lower())
        # 사용자 폴더 이름에 samsung 이 들어갈 수 있어 전체 경로로는 판단하지 않음
        mark = f"{name} {key} {Path(path).name}".lower()
        result.append({"name": name, "path": path, "samsung": "samsung" in mark or "삼성" in mark})
    return result


def pick_browser(choice, browsers):
    """열 브라우저의 (경로, 이름). 경로가 "" 이면 윈도우 기본 브라우저."""
    if choice == "default":
        return "", "Windows 기본 브라우저"
    if choice and browser_file(choice):
        return choice, next((b["name"] for b in browsers if b["path"].lower() == choice.lower()), Path(choice).stem)
    samsung = next((b for b in browsers if b["samsung"]), None)   # 고른 파일이 없어졌을 때도 자동으로
    return (samsung["path"], samsung["name"]) if samsung else ("", "Windows 기본 브라우저")


def app_shortcut(path):
    """브라우저에서 '앱으로 설치'해 생긴 바로 가기인지. 열 화면이 아이콘에 들어 있어 주소를 붙이지 않습니다."""
    if not path.lower().endswith(".lnk"):
        return False
    with open(path, "rb") as file:
        content = file.read(65536)
    return any("--app-id=".encode(code) in content for code in ("utf-16-le", "ascii"))


def start_browser(path, url):
    if path.lower().endswith(".exe"):
        subprocess.Popen([path, url])
    elif ctypes.windll.shell32.ShellExecuteW(None, "open", path, None if app_shortcut(path) else url, None, 1) <= 32:   # 바로 가기
        raise OSError(f"바로 가기를 실행하지 못함: {path}")


def open_dashboard(url):
    """고른 브라우저로 화면을 열고 그 이름을 돌려줌. 열지 못하면 윈도우 기본 브라우저로."""
    try:
        path, name = pick_browser(load_config()["browser"], installed_browsers())
        if path:
            start_browser(path, url)
            return name
    except (OSError, ValueError):
        log_error()
    webbrowser.open(url)
    return "Windows 기본 브라우저"


def browser_setup(body):
    browsers = installed_browsers()
    if "choice" in body:
        choice = clean_path(body.get("choice"))
        if choice not in ("", "default"):
            choice = os.path.expandvars(choice)
            if not browser_file(choice):
                raise AppError("파일을 찾지 못했어요. 브라우저의 실행 파일(.exe)이나 바로 가기(.lnk)의 전체 경로를 넣어 주세요.")
        with LOCK:
            config = load_config()
            config["browser"] = choice
            save_config(config)
    choice = load_config()["browser"]
    result = {"choice": choice, "browsers": [{"name": b["name"], "path": b["path"]} for b in browsers],
              "samsung": next((b["name"] for b in browsers if b["samsung"]), ""),
              "using": pick_browser(choice, browsers)[1]}
    if body.get("open"):
        result["opened"] = open_dashboard(f"http://127.0.0.1:{PORT}/")
    return result


# ---------------------------------------------------------------- 할 일·일정 (이 PC에만 저장)
# 밖의 서비스와 주고받지 않습니다. 반복 항목은 한 건만 두고 다음 날짜를 보여 줍니다.
# 반복 일정은 지나간 날짜를 건너뛰어 보여 주고, 반복 할 일은 완료해야 다음 날짜로 넘어갑니다.
TODO_LISTS = {"task": ("local-task", "할 일"), "event": ("local-event", "일정")}
REPEATS = ("", "daily", "weekly", "monthly")
DONE_DAYS = 10      # 오늘을 포함한 날수
DONE_LIMIT = 200
DONE_CAL_DAYS = 366  # 달력에 완료한 항목을 흐리게 남겨 두는 기간


def clean_repeat(value):
    value = str(value or "")
    if value not in REPEATS:
        raise AppError("반복을 다시 골라 주세요.")
    return value


def next_day(day, repeat, anchor):
    """다음 회차의 날짜. 매월은 처음 정한 날(anchor)을 지키고, 그날이 없는 달은 말일."""
    if repeat != "monthly":
        return day + timedelta(days=7 if repeat == "weekly" else 1)
    year, month = (day.year + 1, 1) if day.month == 12 else (day.year, day.month + 1)
    first_after = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    return date(year, month, min(anchor or day.day, (first_after - timedelta(days=1)).day))


def occurrence(item, first):
    """first 에 보이는 회차의 원래 날짜. 이번 회차만 옮겼으면 옮기기 전 날짜(base)."""
    return item.get("base") or first if first == item["date"] else first


def moved(item, today=None):
    """지금 보여 줄 (시작 날짜, 끝 날짜)."""
    first, last = item["date"], item["endDate"] or item["date"]
    if not (item["repeat"] and item["kind"] == "event" and first and not item["done"]):
        return first, last
    today = today or date.today()
    start = date.fromisoformat(first)
    length = date.fromisoformat(last) - start
    origin = date.fromisoformat(occurrence(item, first))
    while start + length < today:
        start = origin = next_day(origin, item["repeat"], item["day"])
    return start.isoformat(), (start + length).isoformat()


def todo_row(item):
    first, last = moved(item)
    list_id, name = TODO_LISTS[item["kind"]]
    end = item["end"] if item["start"] and (item["end"] > item["start"] or last > first) else ""
    return {"id": item["id"], "projectId": list_id, "title": item["title"], "list": name,
            "priority": 5 if item["important"] else 0, "repeat": bool(item["repeat"]),
            "start": first or None, "end": last or None, "time": item["start"], "endTime": end, "place": item["place"],
            "bt": item.get("bt", "")}


def live_todo(db, item_id):
    item = read_item(db, "todo", str(item_id or ""))
    if item is None:
        raise AppError("삭제됐거나 없는 항목이에요. 새로고침해 주세요.")
    return item


def todos():
    with LOCK, database() as db:
        return all_items(db, "todo")


# ---- 회의록 액션과 기자재 검사 일정은 원래 자료를 그대로 업무 탭에 보여 줌 (따로 복사해 두지 않음)
SOURCE_LISTS = {"action": ("local-action", "회의록 액션"), "equip": ("local-equip", "기자재 일정"), "fu": ("local-fu", "F/U")}


def source_row(kind, row_id, title, detail, day, **extra):
    list_id, name = SOURCE_LISTS[kind]
    return {"id": row_id, "projectId": list_id, "title": title, "list": f"{name} · {detail}" if detail else name,
            "priority": 0, "repeat": False, "start": day, "end": day, "time": "", "endTime": "", "place": "",
            "source": kind, **extra}


MY_NAMES = ("", "나", "본인")   # 담당이 이것이면 내 할 일, 다른 이름이면 확인할 일(F/U)


def action_rows(db):
    """내 액션은 기한이 있는 것을 한 건씩, 남의 액션은 회의마다 "회의명 - F/U" 한 줄로 묶음."""
    for note in all_items(db, "note_"):
        if note.get("deleted") or note.get("push") is False:
            continue
        others = []
        for item in note.get("actions") or []:
            if str(item.get("owner") or "").strip() not in MY_NAMES:
                others.append(item)
            elif item.get("due") and not item.get("done"):
                yield source_row("action", f"act-{note['id']}-{item['id']}", f"[액션] {item['text']}", note.get("title", ""),
                                 item["due"], noteId=note["id"], itemId=item["id"])
        left = [i for i in others if not i.get("done")]
        if left:   # 날짜는 남은 것 중 가장 빠른 기한
            due = min((i["due"] for i in left if i.get("due")), default=note.get("date") or note.get("created", "")[:10])
            yield source_row("fu", f"fu-{note['id']}", f"{note.get('title', '')} - F/U", f"{len(left)}건 남음",
                             due, noteId=note["id"],
                             items=[{k: i.get(k, "") for k in ("id", "text", "owner", "due", "done")} for i in others])


def equip_rows(db, done_since=""):
    """공장검사·입고검사. done_since 를 주면 그 날 뒤에 완료한 것, 아니면 남은 것."""
    for equip in all_items(db, "equip"):
        if equip.get("deleted") or not equip.get("name"):
            continue
        for stage, label in SCHED_STAGES:
            value = equip.get(stage) or {}
            plan, actual = value.get("plan", ""), value.get("actual", "")
            if done_since:
                if actual < done_since:
                    continue
            elif actual or not plan or plan == "-":
                continue
            name = " · ".join(p for p in (equip.get("floor"), equip["name"]) if p)
            yield source_row("equip", f"eqp-{equip['id']}-{stage}", f"{name} {label}", equip.get("vendor", ""),
                             actual if done_since else plan, equipId=equip["id"], stage=stage)


def complete_source(task_id, due):
    """업무 탭에서 완료하면 원래 기록에 반영. 해당하지 않는 번호면 False."""
    if not task_id.startswith(("act-", "eqp-")):
        return False

    def edit(db, put):
        rows = action_rows(db) if task_id.startswith("act-") else equip_rows(db)
        row = next((r for r in rows if r["id"] == task_id), None)
        if row is None or (due and row["end"] != due):
            raise AppError("원래 자료가 바뀌었어요. 새로고침한 뒤 다시 눌러 주세요.")
        if row["source"] == "action":
            note = json.loads(dumps(live_note(db, row["noteId"])))
            next(i for i in note["actions"] if i["id"] == row["itemId"])["done"] = True
            put("note_", note["id"], note)
        else:
            equip = json.loads(dumps(live_equip(db, row["equipId"])))
            equip[row["stage"]] = {**equip[row["stage"]], "actual": date.today().isoformat()}
            put("equip", equip["id"], equip)

    change("완료", edit)
    return True


def dashboard_data():
    everything = todos()
    items = [i for i in everything if not i["done"]]
    since = (date.today() - timedelta(days=DONE_CAL_DAYS)).isoformat()
    finished = [i for i in everything if i["done"] and i["date"] and (i["endDate"] or i["date"]) >= since]
    with LOCK, database() as db:
        actions, equips = list(action_rows(db)), list(equip_rows(db))
    hidden = {str(x) for x in load_config().get("hidden_events") or []}
    now = datetime.now()
    return {
        "connected": True, "offline": False, "errors": [],
        "lists": [{"id": list_id, "name": name} for list_id, name in (*TODO_LISTS.values(), *SOURCE_LISTS.values())],
        "taskLists": [TODO_LISTS["task"][0], SOURCE_LISTS["action"][0], SOURCE_LISTS["fu"][0]],
        "eventLists": [TODO_LISTS["event"][0], SOURCE_LISTS["equip"][0]],
        "fuList": "", "equipList": SOURCE_LISTS["equip"][0], "issueList": "", "issueNoteList": "", "meetingList": "", "actionList": "",
        "tasks": [todo_row(i) for i in items if i["kind"] == "task"] + actions,
        "events": [todo_row(i) for i in items if i["kind"] == "event" and str(i["id"]) not in hidden] + equips,
        "doneTasks": [{**todo_row(i), "done": True} for i in finished if i["kind"] == "task"],
        "doneEvents": [{**todo_row(i), "done": True} for i in finished if i["kind"] == "event" and str(i["id"]) not in hidden],
        "fetchedAt": now.strftime("%H:%M"),
    }


def add_task(body):
    kind, title = body.get("kind"), clean_text(body.get("title"))
    if kind not in TODO_LISTS:
        raise AppError("할 일인지 일정인지 골라 주세요.")
    if not title:
        raise AppError("제목을 입력해 주세요.")
    day = clean_date(body.get("date"))
    if not day and kind != "task":
        raise AppError("날짜를 골라 주세요.")
    start, end = clean_clock(body.get("start")), clean_clock(body.get("end"))
    if not day:   # 날짜 없는 할 일: 시간·반복 없이 목록에 계속 보임
        start = end = ""
        if body.get("repeat"):
            raise AppError("반복하려면 날짜를 골라 주세요.")
    if end and not start:
        raise AppError("시작 시간을 입력해 주세요.")
    if start and end and end <= start:
        raise AppError("끝 시간은 시작 시간보다 늦어야 해요.")
    if kind == "event" and start and not end:   # 일정의 끝 시간이 없으면 1시간
        end = min((datetime.fromisoformat(f"{day}T{start}") + timedelta(hours=1)).strftime("%H:%M"), "23:59") \
            if start < "23:00" else "23:59"
    repeat = clean_repeat(body.get("repeat"))
    follow = str(body.get("followFor") or "")
    new_id = secrets.token_hex(8)
    bt = str(body.get("bt") or "")

    def edit(db, put):
        if bt:
            live_bt(db, bt)
        put("todo", new_id, {"id": new_id, "kind": kind, "bt": bt, "title": title, "date": day, "endDate": day,
                             "start": start, "end": end, "important": bool(body.get("important")),
                             "place": clean_text(body.get("place"), 200) if kind == "event" else "", "memo": "",
                             "repeat": repeat, "day": date.fromisoformat(day).day if day else 0, "done": "",
                             "created": now_text(), "order": next_order(db, "todo")})

    change("일정 추가" if kind == "event" else "할 일 추가", edit)
    if follow:
        attach_task(follow, new_id)
        mark_followed(follow, date.today().isoformat())
    return {"id": new_id}


def complete(body):
    due = clean_date(body.get("due"))
    if complete_source(str(body.get("taskId") or ""), due):
        return {}

    def edit(db, put):
        item = live_todo(db, body.get("taskId"))
        if item["done"]:
            return
        first, last = moved(item)
        if due and last != due:
            raise AppError("날짜가 바뀐 항목이에요. 새로고침한 뒤 다시 눌러 주세요.")
        if not (item["repeat"] and first):
            put("todo", item["id"], {**item, "done": now_text()})
            return
        # 이번 회차는 완료 기록으로 남기고, 원래 항목은 다음 날짜로
        copy_id = secrets.token_hex(8)
        put("todo", copy_id, {**item, "id": copy_id, "date": first, "endDate": last, "repeat": "", "base": "", "done": now_text()})
        start = date.fromisoformat(first)
        length = date.fromisoformat(last) - start
        following = next_day(date.fromisoformat(occurrence(item, first)), item["repeat"], item["day"])
        put("todo", item["id"], {**item, "base": "", "date": following.isoformat(), "endDate": (following + length).isoformat()})

    change("완료", edit)
    return {}


def done_list(body):
    """최근에 완료한 항목."""
    first = (date.today() - timedelta(days=DONE_DAYS - 1)).isoformat()
    found = sorted((i for i in todos() if i["done"][:10] >= first), key=lambda i: i["done"], reverse=True)
    result = {"days": DONE_DAYS, "more": []}
    for key, kind in (("tasks", "task"), ("events", "event")):
        rows = [{**todo_row(i), "doneDay": i["done"][:10], "doneTime": i["done"][11:16]} for i in found if i["kind"] == kind]
        if len(rows) > DONE_LIMIT:
            result["more"].append(key)
        if key == "events":
            with LOCK, database() as db:
                rows += [{**r, "doneDay": r["end"], "doneTime": ""} for r in equip_rows(db, first)]
            rows.sort(key=lambda r: r["doneDay"], reverse=True)
        result[key] = rows[:DONE_LIMIT]
    return result


def done_all(body):
    """검색용: 완료한 할 일·일정 전부 (기간 제한 없음, 숨긴 일정 제외). 최근에 완료한 것부터."""
    hidden = {str(x) for x in load_config().get("hidden_events") or []}
    found = sorted((i for i in todos() if i["done"] and str(i["id"]) not in hidden), key=lambda i: i["done"], reverse=True)
    return {"items": [{"id": i["id"], "kind": i["kind"], "title": i["title"], "doneDay": i["done"][:10], "place": i["place"],
                       "memo": i["memo"], "result": i.get("result", "")} for i in found]}


def reopen_todo(body):
    """완료한 할 일·일정을 다시 살림 (반복 항목은 완료할 때 남겨 둔 이번 회차가 한 번짜리로 살아남)."""
    def edit(db, put):
        item = live_todo(db, body.get("taskId"))
        if not item["done"]:
            return
        put("todo", item["id"], {**item, "done": ""})

    change("완료 취소", edit)
    return {}


def delete_task(body):
    def edit(db, put):
        item = live_todo(db, body.get("taskId"))
        put("todo", item["id"], None)
        if item.get("link"):   # 일정앱에서도 지우도록 표시를 남김
            put("syncdel", item["id"], {"id": item["id"], **{k: item["link"][k] for k in ("p", "t")}})

    change("할 일·일정 삭제", edit)
    return {}


# ---------------------------------------------------------------- Task (계획을 세워 하는 큰 업무)
# Task 에 딸린 할 일은 따로 두지 않고 할 일(todo) 한 곳에 저장하며 bt 로 연결합니다.
BT_LIMIT = 500      # 진행 기록·자료 링크 수


def live_bt(db, item_id):
    item = read_item(db, "bigtask", str(item_id or ""))
    if item is None or item.get("deleted"):
        raise AppError("삭제됐거나 없는 Task예요. 새로고침해 주세요.")
    return item


# 프로젝트 목록은 설정에서 고치고, Task 에서는 눌러 고름. "*" = 전체(나중에 더한 프로젝트 포함)
ALL_PJT = "*"
PJT_LIMIT = 60


def pjt_names(db):
    item = read_item(db, "pjtlist", "main")
    return list(item["names"]) if item else []


def clean_pjts(value):
    if not isinstance(value, list):
        return []
    names = []
    for raw in value[:PJT_LIMIT + 1]:
        name = clean_text(raw, 60)
        if name == ALL_PJT:
            return [ALL_PJT]
        if name and name not in names:
            names.append(name)
    return names


def pjt_meta(body):
    action, name, new = body.get("action"), clean_text(body.get("name"), 60), clean_text(body.get("to"), 60)
    if action not in ("add", "rename", "delete") or not name or name == ALL_PJT:
        raise AppError("프로젝트 이름을 확인해 주세요.")

    def edit(db, put):
        names = pjt_names(db)
        if action == "add":
            if name in names:
                raise AppError("이미 있는 프로젝트예요.")
            if len(names) >= PJT_LIMIT:
                raise AppError("프로젝트가 너무 많아요.")
            names.append(name)
        else:
            if name not in names:
                raise AppError("없는 프로젝트예요. 새로고침해 주세요.")
            if action == "rename":
                if not new or new == ALL_PJT or new in names:
                    raise AppError("다른 이름을 입력해 주세요.")
                names[names.index(name)] = new
            else:
                names.remove(name)
            for task in all_items(db, "bigtask"):
                old = bt_view(task)["pjts"]
                if name in old:
                    changed = [new if x == name else x for x in old] if action == "rename" else [x for x in old if x != name]
                    put("bigtask", task["id"], {**task, "pjts": changed})
        put("pjtlist", "main", {"names": names})

    change("프로젝트 목록 수정", edit)
    return {}


# 알림: 매월·매년 정한 날과 매일 한마디. 정한 시각이 지나면 화면에서 하루 한 번 띄움
ALARM_LIMIT = 100


def alarm_data(db):
    item = read_item(db, "alarm", "main") or {}
    return {"items": list(item.get("items") or []), "daily": bool(item.get("daily", True)),
            "quotes": item.get("quotes"), "time": item.get("time") or "08:00",
            "holidays": item.get("holidays") or ""}


def alarm_meta(body):
    action, item_id = body.get("action"), str(body.get("id") or "")
    if action not in ("save", "delete", "options"):
        raise AppError("알 수 없는 동작이에요.")
    row = None
    if action == "save":
        every = body.get("every")
        title, message = clean_text(body.get("title"), 100), clean_block(body.get("message"), 500)
        try:
            month, day = int(body.get("month") or 0), int(body.get("day") or 0)
            if every == "year":
                date(2024, month, day)   # 윤년 기준: 2/29 도 받음
            elif every != "month" or not 1 <= day <= 31:
                raise ValueError
        except (TypeError, ValueError):
            raise AppError("알림 날짜를 확인해 주세요.")
        off = body.get("off") or "on"   # 휴일일 때: 그날 / 다음 평일 / 앞 평일
        if off not in ("on", "next", "prev"):
            raise AppError("휴일일 때 어떻게 할지 골라 주세요.")
        if not title:
            raise AppError("알림 이름을 적어 주세요.")
        row = {"id": item_id or secrets.token_hex(6), "every": every, "month": month if every == "year" else 0,
               "day": day, "off": off, "title": title, "message": message}

    def edit(db, put):
        data = alarm_data(db)
        if action == "delete":
            data["items"] = [x for x in data["items"] if x["id"] != item_id]
        elif action == "save":
            if any(x["id"] == item_id for x in data["items"]):
                data["items"] = [row if x["id"] == item_id else x for x in data["items"]]
            else:
                data["items"].append(row)
            if len(data["items"]) > ALARM_LIMIT:
                raise AppError(f"알림은 {ALARM_LIMIT}개까지 저장할 수 있어요.")
        else:
            data["daily"] = bool(body.get("daily"))
            data["time"] = clean_clock(body.get("time")) or "08:00"
            data["quotes"] = None if body.get("quotes") is None else clean_block(body.get("quotes"), 20000)
            data["holidays"] = clean_block(body.get("holidays"), 5000)
        put("alarm", "main", data)

    change({"save": "알림 저장", "delete": "알림 삭제", "options": "알림 설정"}[action], edit)
    return {}


def note_templates(db):
    item = read_item(db, "notetmpl", "main")
    return list(item["items"]) if item else []


def tmpl_meta(body):
    """자주 하는 회의의 틀(제목·기본 항목)."""
    action, item_id = body.get("action"), str(body.get("id") or "")
    title, text = clean_text(body.get("title"), 180), clean_block(body.get("body"), 5000)
    if action not in ("save", "delete"):
        raise AppError("알 수 없는 동작이에요.")
    if action == "save" and not title:
        raise AppError("회의 제목을 적어 주세요.")

    def edit(db, put):
        items = note_templates(db)
        if action == "delete":
            items = [t for t in items if t["id"] != item_id]
        else:
            row = {"id": item_id or secrets.token_hex(6), "title": title, "body": text}
            if any(t["id"] == item_id for t in items):
                items = [row if t["id"] == item_id else t for t in items]
            else:
                items.append(row)
        if len(items) > 30:
            raise AppError("회의 틀은 30개까지 저장할 수 있어요.")
        put("notetmpl", "main", {"items": items})

    change("회의 틀 삭제" if action == "delete" else "회의 틀 저장", edit)
    return {}


TMPL_TODOS = 40     # 틀 하나에 넣는 할 일 수


def task_templates(db):
    item = read_item(db, "tasktmpl", "main")
    return list(item["items"]) if item else []


def tmpl_todos(text):
    """한 줄에 하나, "할 일 | 마감 며칠 전". 숫자가 없으면 마감일(0)."""
    rows = []
    for line in clean_block(text, 10000).split("\n"):
        if not line.strip():
            continue
        name, _, when = line.partition("|")
        name, when = clean_text(name), when.strip()
        found = re.fullmatch(r"(?:마감\s*)?(\d{1,3})\s*(?:일\s*(?:전)?)?", when)
        if not name:
            raise AppError(f"할 일 이름이 없는 줄이 있어요: {line.strip()[:40]}")
        if when and when not in ("마감일", "당일") and not found:
            raise AppError(f"'{name[:40]}' 줄의 | 뒤에는 마감 며칠 전인지 숫자로 적어 주세요.")
        rows.append({"title": name, "before": int(found.group(1)) if found else 0})
    if len(rows) > TMPL_TODOS:
        raise AppError(f"할 일은 {TMPL_TODOS}개까지 넣을 수 있어요.")
    return rows


def task_tmpl(body):
    """순서가 정해진 업무의 틀(이름·개요·할 일과 마감 며칠 전)."""
    action, item_id = body.get("action"), str(body.get("id") or "")
    if action not in ("save", "delete"):
        raise AppError("알 수 없는 동작이에요.")
    title, plan = clean_text(body.get("title")), clean_block(body.get("plan"), 10000)
    todos = tmpl_todos(body.get("todos")) if action == "save" else []
    if action == "save" and not title:
        raise AppError("틀 이름을 적어 주세요.")

    def edit(db, put):
        items = task_templates(db)
        if action == "delete":
            items = [t for t in items if t["id"] != item_id]
        else:
            row = {"id": item_id or secrets.token_hex(6), "title": title, "plan": plan, "todos": todos}
            if any(t["id"] == item_id for t in items):
                items = [row if t["id"] == item_id else t for t in items]
            else:
                items.append(row)
        if len(items) > 30:
            raise AppError("Task 틀은 30개까지 저장할 수 있어요.")
        put("tasktmpl", "main", {"items": items})

    change("Task 틀 삭제" if action == "delete" else "Task 틀 저장", edit)
    return {}


def bt_save(body):
    item_id = str(body.get("id") or "")
    new_id = item_id or secrets.token_hex(8)
    # 틀로 만들 때 함께 넣는 할 일. Task 와 한 번에 저장해서 되돌리기도 한 번
    todos = [] if item_id else body.get("todos") or []
    if not isinstance(todos, list) or len(todos) > TMPL_TODOS or not all(isinstance(t, dict) for t in todos):
        raise AppError("할 일 목록이 올바르지 않아요.")
    todos = [(clean_text(t.get("title")), clean_date(t.get("date"))) for t in todos]
    if not all(name for name, _ in todos):
        raise AppError("할 일 이름을 입력해 주세요.")

    def edit(db, put):
        item = dict(live_bt(db, item_id)) if item_id else {"id": new_id, "title": "", "due": "", "pjts": [], "plan": "",
                                                           "progress": "", "logs": [], "links": [], "done": "", "created": now_text(),
                                                           "progressAt": now_text()}
        if "title" in body:
            item["title"] = clean_text(body.get("title"))
        if "due" in body:
            item["due"] = clean_date(body.get("due"))
        if "pjts" in body:
            item["pjts"] = clean_pjts(body.get("pjts"))
        if "plan" in body:
            item["plan"] = clean_block(body.get("plan"), 10000)
        if "progress" in body:
            progress = clean_block(body.get("progress"), 20000)
            if progress != bt_view(item)["progress"]:
                item["progressAt"] = now_text()
            item["progress"] = progress
        if not item["title"]:
            raise AppError("Task 이름을 입력해 주세요.")
        put("bigtask", new_id, item)
        order = next_order(db, "todo") if todos else 0
        for n, (name, day) in enumerate(todos):
            todo_id = secrets.token_hex(8)
            put("todo", todo_id, {"id": todo_id, "kind": "task", "bt": new_id, "title": name, "date": day, "endDate": day,
                                  "start": "", "end": "", "important": False, "place": "", "memo": "", "repeat": "",
                                  "day": date.fromisoformat(day).day if day else 0, "done": "", "created": now_text(), "order": order + n})

    change("Task 수정" if item_id else "Task 등록", edit)
    return {"id": new_id}


def bt_link_value(body):
    raw = clean_path(body.get("path"))
    if not raw:
        raise AppError("자료의 위치(폴더·파일 경로나 웹 주소)를 넣어 주세요.")
    if raw.lower().startswith(("http://", "https://")):
        return "site", clean_url(raw)
    path = Path(os.path.expandvars(raw))
    kind = "folder" if path.is_dir() else "file"
    check_path(kind, raw)
    return kind, raw


def bt_action(body):
    action, item_id = body.get("action"), str(body.get("id") or "")
    if action == "link-open":
        with LOCK, database() as db:
            item = live_bt(db, item_id)
        link = next((x for x in item["links"] if x["id"] == body.get("linkId")), None)
        if link is None:
            raise AppError("없는 자료예요. 새로고침해 주세요.")
        if link["kind"] == "site":
            return {"url": link["path"]}
        try:
            launch(str(check_path(link["kind"], link["path"])))
        except OSError:
            raise AppError("열지 못했어요. 이 파일을 여는 프로그램이 있는지 확인해 주세요.")
        return {}
    labels = {"archive": "Task 보관", "reopen": "Task 다시 열기", "delete": "Task 삭제",
              "link-add": "자료 링크 추가", "link-delete": "자료 링크 삭제",
              "todo-reopen": "완료 취소", "todo-result": "결과 저장", "star": "Task 별표"}
    if action not in labels:
        raise AppError("알 수 없는 작업이에요.")

    def edit(db, put):
        if action == "todo-reopen":
            todo = live_todo(db, body.get("taskId"))
            put("todo", todo["id"], {**todo, "done": ""})
            return
        if action == "todo-result":
            todo = live_todo(db, body.get("taskId"))
            put("todo", todo["id"], {**todo, "result": clean_block(body.get("text"), 2000)})
            return
        item = json.loads(dumps(live_bt(db, item_id)))
        if action == "star":
            item["star"] = bool(body.get("value"))
        elif action == "archive":
            item["done"] = now_text()
        elif action == "reopen":
            item["done"] = ""
        elif action == "delete":   # 할 일은 남기고 연결만 뗌
            for todo in all_items(db, "todo"):
                if todo.get("bt") == item_id:
                    put("todo", todo["id"], {**todo, "bt": ""})
            put("bigtask", item_id, None)
            return
        elif action == "link-add":
            if len(item["links"]) >= BT_LIMIT:
                raise AppError("자료 링크가 너무 많아요.")
            kind, path = bt_link_value(body)
            label = clean_text(body.get("label"), 100) or path.rstrip("\\/").replace("\\", "/").split("/")[-1]
            item["links"].append({"id": secrets.token_hex(6), "kind": kind, "path": path, "label": label})
        elif action == "link-delete":
            item["links"] = [x for x in item["links"] if x["id"] != body.get("linkId")]
        put("bigtask", item_id, item)

    change(labels[action], edit)
    return {}


def bt_view(item):
    """예전 모양(프로젝트 한 칸, 한 줄씩 적던 진행 기록)도 지금 모양으로 보여 줌."""
    view = dict(item)
    view.setdefault("progressAt", view.get("created", ""))
    if "pjts" not in view:
        view["pjts"] = [view["pjt"]] if view.get("pjt") else []
    if "progress" not in view:
        lines = [f"{x['date']}  {x['text']}" for x in sorted(view.get("logs", []), key=lambda x: x["date"])]
        view["progress"] = "\n".join(lines)
    return view


def bt_todos(db):
    """Task 에 연결한 할 일(완료한 것 포함)."""
    rows = []
    for item in all_items(db, "todo"):
        if item.get("bt"):
            first, last = moved(item)
            rows.append({"id": item["id"], "bt": item["bt"], "title": item["title"], "due": last or "",
                         "done": item["done"], "created": item["created"],
                         "result": item.get("result", "")})
    return sorted(rows, key=lambda r: (bool(r["done"]), r["due"] or "9999", r["created"]))


# ---------------------------------------------------------------- 수정
# 화면을 열 때의 값(before)과 저장한 값(after)을 비교해 바꾼 칸만 저장합니다.
EDIT_WHEN = ("date", "endDate", "start", "end")
EDIT_GROUPS = (("title", ("title",)), ("when", EDIT_WHEN), ("important", ("important",)),
               ("memo", ("memo", "place")), ("repeat", ("repeat",)))


def edit_view(item):
    """수정 창에 보여 주는 값."""
    first, last = moved(item)
    return {"title": item["title"], "date": first, "endDate": last, "start": item["start"], "end": item["end"],
            "important": item["important"], "place": item["place"], "memo": item["memo"], "repeat": item["repeat"]}


def edit_values(raw):
    if not isinstance(raw, dict):
        raise AppError("수정할 내용이 올바르지 않아요.")
    values = {key: str(raw.get(key) or "") for key in ("title", "repeat", *EDIT_WHEN)}
    return {**values, "important": bool(raw.get("important")), "place": clean_text(raw.get("place"), 200),
            "memo": str(raw.get("memo") or "").replace("\r\n", "\n")}


def changed_groups(before, after):
    return [(name, keys) for name, keys in EDIT_GROUPS if any(before[k] != after[k] for k in keys)]


def check_edit(before, after):
    changed = [name for name, _ in changed_groups(before, after)]
    if "title" in changed and not clean_text(after["title"]):
        raise AppError("제목을 입력해 주세요.")
    if "memo" in changed and len(after["memo"]) > 20000:
        raise AppError("메모가 너무 길어요.")
    if "when" in changed:
        first = clean_date(after["date"])
        last = clean_date(after["endDate"]) or first
        start, end = clean_clock(after["start"]), clean_clock(after["end"])
        if last < first:
            raise AppError("끝 날짜는 시작 날짜보다 빠를 수 없어요.")
        if end and not start:
            raise AppError("시작 시간을 입력해 주세요.")
        if start and end and first == last and end <= start:
            raise AppError("끝 시간은 시작 시간보다 늦어야 해요.")


def task_detail(body):
    with LOCK, database() as db:
        item = live_todo(db, body.get("taskId"))
    return {"values": edit_view(item), "repeat": bool(item["repeat"]), "equip": False,
            "doneAt": item["done"], "result": item.get("result", "")}


def edit_task(body):
    before, after = edit_values(body.get("before")), edit_values(body.get("after"))
    if not changed_groups(before, after):
        return {}
    check_edit(before, after)
    repeat = clean_repeat(after["repeat"])

    def edit(db, put):
        item = live_todo(db, body.get("taskId"))
        current = edit_view(item)
        new = dict(item)
        changed = changed_groups(before, after)
        for name, keys in changed:
            if any(current[k] != before[k] and current[k] != after[k] for k in keys):
                raise AppError("그 사이 바뀐 항목이에요. 새로고침한 뒤 다시 수정해 주세요.")
            for key in keys:
                new[key] = after[key]
        names = {name for name, _ in changed}
        if "title" in names:
            new["title"] = clean_text(after["title"])
        if "when" in names:
            if not after["date"] and item["kind"] != "task":
                raise AppError("날짜를 골라 주세요.")
            new["endDate"] = (after["endDate"] or after["date"]) if after["date"] else ""
            # 매월 반복을 "이번 회차만" 옮길 때는 처음 정한 날(day)을 그대로 둬서 다음 회차는 원래 날짜로 감
            # 날짜는 그대로 두고 시간만 바꿀 때도 마찬가지. base = 이번 회차의 원래 날짜
            once = (bool(body.get("once")) or after["date"] == before["date"]) and item["repeat"] == "monthly" and \
                repeat == "monthly" and item["day"] and after["date"]
            new["day"] = item["day"] if once else (date.fromisoformat(after["date"]).day if after["date"] else 0)
            new["base"] = occurrence(item, current["date"]) if once else ""
            if not after["date"]:   # 날짜 없는 할 일은 시간도 없음
                new["start"] = new["end"] = ""
        elif "repeat" in names and current["date"]:   # 반복만 바꾸면 지금 보이는 날짜부터
            new.update(date=current["date"], endDate=current["endDate"], base="",
                       day=date.fromisoformat(current["date"]).day)
        if repeat and not new["date"]:
            raise AppError("반복하려면 날짜를 골라 주세요.")
        put("todo", item["id"], new)

    change("할 일·일정 수정", edit)
    return {}


def duplicate_task(body):
    """일정·할 일을 그대로 한 부 더 만듦. shift = 며칠 뒤로 옮길지, start·end = 시간을 바꿀 때. 반복은 복사하지 않음."""
    try:
        shift = int(body.get("shift") or 0)
    except (TypeError, ValueError):
        raise AppError("옮길 날수가 올바르지 않아요.")
    if abs(shift) > 3660:
        raise AppError("옮길 날수가 너무 커요.")
    new_id = secrets.token_hex(8)

    def edit(db, put):
        item = live_todo(db, body.get("taskId"))
        first, last = moved(item)
        if not first:   # 날짜 없는 할 일은 그대로 한 부 더
            put("todo", new_id, {**unlinked(item), "result": "", "id": new_id, "repeat": "", "done": "", "created": now_text(),
                                 "order": next_order(db, "todo")})
            return
        first_day = date.fromisoformat(first) + timedelta(days=shift)
        last_day = date.fromisoformat(last) + timedelta(days=shift)
        start, end = item["start"], item["end"]
        if "start" in body:
            start, end = clean_clock(body.get("start")), clean_clock(body.get("end"))
            if end and not start:
                raise AppError("시작 시간을 입력해 주세요.")
            if start and end and first_day == last_day and end <= start:
                raise AppError("끝 시간은 시작 시간보다 늦어야 해요.")
        put("todo", new_id, {**unlinked(item), "result": "", "id": new_id, "date": first_day.isoformat(), "endDate": last_day.isoformat(),
                             "day": first_day.day, "start": start, "end": end, "repeat": "", "done": "",
                             "created": now_text(), "order": next_order(db, "todo")})

    change("복제", edit)
    return {"id": new_id}


def forget_remote_account():
    """예전 연동에서 PC에 남은 접속 정보와 보내지 못한 작업을 지움."""
    for name in ("token.bin", "cache.json"):
        (DATA / name).unlink(missing_ok=True)
    with LOCK, database() as db:
        with db:
            db.execute("DELETE FROM item WHERE kind='outbox'")


def startup_cleanup():
    """일정앱 연동을 켜 둔 경우에는 저장한 토큰을 그대로 둠."""
    if not load_config().get("sync_on"):
        forget_remote_account()


def mark_followed(request_id, value):
    with LOCK, database() as db:
        with db:
            item = read_item(db, "request", request_id)
            if item:
                write_item(db, "request", request_id, {**item, "followed": value})


def pin_task(body):
    """마감일과 상관없이 '오늘' 칸에 올리기. 이 PC에 표시합니다."""
    task = str(body.get("taskId", ""))
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", task):
        raise AppError("할 일 정보가 올바르지 않아요.")
    # end: 올릴 때의 마감일. 반복 할 일이 다음 날짜로 넘어가면 올린 표시가 풀림
    item = {"id": task, "end": clean_date(body.get("end"))} if body.get("on") else None
    change("오늘 할 일에 올리기" if item else "오늘 할 일에서 내리기", lambda db, put: put("todaypin", task, item))
    return {}


def clean_clock(value):
    value = str(value or "").strip()
    if value and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value):
        raise AppError("시간 형식이 올바르지 않아요.")
    return value


# ---------------------------------------------------------------- 장비 일정 (기계설치 탭)
# 발주 담당과 이야기하는 단위(장비 × 층)로 직접 적는 일정표. Module·Tag 상세는 기계설치 통합에서 관리합니다.
# 날짜 칸: rq = 입고요청일(내 요청), av = 입고예정일(업체 가능일), fi = 공장검사, si = 입고검사(현장입고).
# fi·si 의 값: plan = 날짜, ""(미정), "-"(해당없음) / actual = 완료일.
SCHED_STAGES = (("fi", "공장검사"), ("si", "입고일"))
SCHED_TEXTS = {"gong": ("공종", 40), "name": ("기자재명", 120), "batch": ("차수", 20), "qty": ("수량", 20), "tags": ("태그번호", 600),
               "vendor": ("Vendor", 80), "scope": ("Scope", 120), "tc": ("T/C", 8)}
SCHED_COLUMNS = (("gong", "공종"), ("name", "기자재명"), ("batch", "차수"), ("qty", "수량"), ("tags", "태그번호"), ("other", "층/종류"),
                 ("vendor", "Vendor"), ("scope", "Scope"), ("tc", "T/C"), ("rq", "입고요청일"), ("av", "입고예정일"), ("fi", "공장검사"),
                 ("si", "입고일"), ("notes", "비고"))
GONG_WORDS = {"기계": "기계", "hvac": "HVAC", "공조": "HVAC", "배관": "배관", "piping": "배관"}
SCHED_KINDS = ("Tank", "Pump", "교반기", "공조 팬", "블로워", "탈취설비", "탈수기", "멤브레인/필터", "기타")
SCHED_FLOORS = ("B1F", "1F", "2F", "3F", "RF")
IMPORT_LIMIT = 30_000_000


def real_date(value):
    text = str(value or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return ""
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return ""


def slot(plan="", actual=""):
    return {"plan": plan, "actual": actual}


def sched_date(value, label):
    """직접 적은 날짜: 12/1, 12.1, 1201, 12월 1일, 2026-12-01. 빈칸 = 미정, '-' = 해당없음."""
    text = str(value or "").strip()
    if not text:
        return ""
    if text.lower() in ("-", "–", "x", "n/a", "na", "해당없음"):
        return "-"
    text = re.sub(r"\s+\d{1,2}:\d{2}(:\d{2})?$", "", text)   # 엑셀에서 붙여넣은 시각은 버림
    american = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", text)
    if american:
        text = f"{american[3]}-{american[1]}-{american[2]}"
    if re.fullmatch(r"\d{8}", text):
        text = f"{text[:4]}-{text[4:6]}-{text[6:]}"
    elif re.fullmatch(r"\d{4}", text):
        text = f"{text[:2]}/{text[2:]}"
    day = loose_date(text, date.today().isoformat())
    if not day:
        raise AppError(f"{label} 날짜를 읽지 못했어요. 12/1 이나 2026-12-01 처럼 적어 주세요.")
    return day


# ---- 층별 슬라브·수조상부 일정 (층 하나에 한 건, 이름 = 층)
SLAB_PARTS = (("slab", "슬라브"), ("top", "수조상부"))


def slab_parts(floor):
    """수조상부는 지하층과 1층에만."""
    return SLAB_PARTS if re.match(r"(B\d|BF|지하|1F|1층)", floor) else SLAB_PARTS[:1]


def empty_slab(floor):
    return {"id": floor, **{key: {"start": "", "end": ""} for key, _ in SLAB_PARTS}}


def save_slab(body):
    floor, part = str(body.get("floor") or ""), body.get("part")
    word = dict(slab_parts(floor)).get(part)
    if not word:
        raise AppError("이 층에는 넣을 수 없는 일정이에요.")
    values = {}
    for key, label in (("start", "시작"), ("end", "마지막")):
        if key in body:
            day = sched_date(body[key], f"{word} {label}")
            values[key] = "" if day == "-" else day

    def edit(db, put):
        if floor not in sched_meta(db)["floors"]:
            raise AppError("목록에 없는 층이에요.")
        old = read_item(db, "slab", floor) or empty_slab(floor)
        item = {**old, part: {**old[part], **values}}
        put("slab", floor, item if item != empty_slab(floor) else None)

    change(f"{floor} {word} 일정", edit)
    return {}


def move_slab(db, put, floor, fresh):
    """층 이름을 바꾸면 일정도 옮기고(합치면 받는 층의 날짜 우선), 층을 지우면(fresh="") 함께 지움."""
    old = read_item(db, "slab", floor)
    if not old:
        return
    if fresh:
        target = read_item(db, "slab", fresh) or empty_slab(fresh)
        put("slab", fresh, {"id": fresh, **{key: target[key] if any(target[key].values()) else old[key] for key, _ in SLAB_PARTS}})
    put("slab", floor, None)


def slab_state(start, end, today):
    """(설명, 모양). 화면의 slabState 와 같은 기준."""
    days = lambda day: (date.fromisoformat(day) - date.fromisoformat(today)).days
    if start and end and end < start:
        return "날짜 확인", "bad"
    if end and end < today:
        return "종료", "over"
    if start and start > today:
        return f"시작 D-{days(start)}", "soon" if days(start) <= 7 else ""
    if start == today:
        return "오늘 시작", "on"
    if end == today:
        return "오늘 마지막", "on"
    if start:
        return "진행 중" + (f" · 마지막 D-{days(end)}" if end else ""), "on"
    return (f"마지막 D-{days(end)}", "") if end else ("", "")


def slab_lines(slab, floor, today):
    """보고서에 넣을 (구분, 시작, 마지막, 상태). 날짜를 적은 것만."""
    if not slab:
        return []
    return [(word, slab[key]["start"], slab[key]["end"], slab_state(slab[key]["start"], slab[key]["end"], today)[0])
            for key, word in slab_parts(floor) if any(slab[key].values())]


def slab_text(line):
    word, start, end, state = line
    return f"{word}   시작 {start or '미정'}  ~  마지막 {end or '미정'}" + (f"   ({state})" if state else "")


# ---- 종류·층·열 설정
def sched_meta(db):
    saved = read_item(db, "equipmeta", "meta") or {}
    return {"id": "meta", "kinds": saved.get("kinds", list(SCHED_KINDS)), "floors": saved.get("floors", list(SCHED_FLOORS)),
            "hidden": [k for k in saved.get("hidden", []) if k in dict(SCHED_COLUMNS)]}   # 없앤 열은 빼고


def live_equip(db, item_id):
    item = read_item(db, "equip", str(item_id or ""))
    if item is None or item.get("deleted"):
        raise AppError("삭제됐거나 없는 장비예요.")
    return item


def new_equip(db):
    return {"id": secrets.token_hex(6), "created": now_text(), "deleted": "", "order": next_order(db, "equip"),
            "kind": "", "floor": "", **{key: "" for key in SCHED_TEXTS}, "rq": "", "av": "", "fi": slot(), "si": slot(),
            "notes": [], "src": ""}


def order_after(db, anchor):
    later = [i["order"] for i in all_items(db, "equip") if i["order"] > anchor["order"]]
    return (anchor["order"] + min(later)) / 2 if later else anchor["order"] + 1


def gong_name(value):
    """공종은 기계·HVAC·배관. 같은 뜻으로 적은 말은 맞춰 주고, 그 밖의 값은 적은 그대로 둠."""
    text = clean_text(value, SCHED_TEXTS["gong"][1])
    return GONG_WORDS.get(text.replace(" ", "").lower(), text)


def tc_mark(value):
    """타워크레인 작업 칸은 "T/C" 또는 빈칸. 붙여넣은 O·✓ 같은 표시도 받음."""
    text = "T/C" if value is True else str(value or "").replace(" ", "").upper()
    if text in ("", "-", "–", "X", "N"):
        return ""
    if text in ("T/C", "TC", "O", "○", "●", "Y", "V", "✓", "✔"):
        return "T/C"
    raise AppError("T/C 칸은 O 로 표시하거나 비워 두세요.")


def clean_tags(value, limit):
    """태그번호 칸은 쉼표·줄바꿈으로 나눈 목록. 줄바꿈은 쉼표로 바꿔 한 줄로."""
    lines = [" ".join(line.split()) for line in str(value or "").replace("\r", "").split("\n")]
    return ", ".join(line for line in lines if line)[:limit]


def apply_equip(item, values, meta):
    for key, (label, limit) in SCHED_TEXTS.items():
        if key in values:
            item[key] = (gong_name(values[key]) if key == "gong" else tc_mark(values[key]) if key == "tc"
                         else clean_tags(values[key], limit) if key == "tags" else clean_text(values[key], limit))
    for key, group, label in (("kind", "kinds", "종류"), ("floor", "floors", "층")):
        if key in values:
            chosen = clean_text(values[key], 40)
            if chosen and chosen not in meta[group]:
                raise AppError(f"목록에 없는 {label}이에요. [종류·층 관리]에서 먼저 추가해 주세요.")
            item[key] = chosen
    for key, label in (("rq", "입고요청일"), ("av", "입고예정일")):
        if key in values:
            day = sched_date(values[key], label)
            item[key] = "" if day == "-" else day
    for stage, label in SCHED_STAGES:
        value = dict(item[stage])
        if stage in values:
            value["plan"] = sched_date(values[stage], label)
            if value["plan"] == "-":
                value["actual"] = ""
        if f"{stage}_done" in values:
            done = values[f"{stage}_done"]
            if done and value["plan"] == "-":
                raise AppError("해당없음인 칸은 완료로 바꿀 수 없어요.")
            if done is True:
                value["actual"] = date.today().isoformat()
            elif not done:
                value["actual"] = ""
            else:
                day = sched_date(done, f"{label} 완료일")
                value["actual"] = "" if day == "-" else day
        item[stage] = value
    return item


def save_equip(body):
    """칸 하나 또는 여러 칸 저장. id 가 없으면 새 줄(after 가 있으면 그 줄 아래에)."""
    item_id, values = str(body.get("id") or ""), body.get("set") or {}
    if not isinstance(values, dict):
        raise AppError("바꿀 내용이 없어요.")

    def edit(db, put):
        if item_id:
            item = json.loads(dumps(live_equip(db, item_id)))
        else:
            item = new_equip(db)
            if body.get("after"):
                anchor = live_equip(db, body["after"])
                item["order"] = order_after(db, anchor)
        apply_equip(item, values, sched_meta(db))
        remark = str(body.get("note") or "").replace("\r", "").strip()[:2000]
        if remark:
            item["notes"].insert(0, {"id": secrets.token_hex(4), "date": date.today().isoformat(),
                                     "text": remark, "created": now_text()})
        put("equip", item["id"], item)
        return {"id": item["id"]}

    return change("장비 일정 수정" if item_id else "장비 추가", edit)


def add_batch(body):
    """같은 장비의 다음 차수 줄. 보고 있던 줄에 차수 이름이 없으면 1차로 이름 붙임."""
    def edit(db, put):
        src = live_equip(db, body.get("id"))
        norm = lambda r: "".join(r["name"].split()).lower()
        same = [r for r in all_items(db, "equip") if not r.get("deleted") and norm(src) and r["kind"] == src["kind"] and norm(r) == norm(src)] or [src]
        used = {int(m.group(1)) for r in same if (m := re.match(r"\s*(\d+)\s*차", r["batch"]))}
        if not src["batch"] and 1 not in used:
            put("equip", src["id"], {**src, "batch": "1차"})
            used.add(1)
        number = max(used, default=0) + 1
        item = {**new_equip(db), **{key: src[key] for key in ("gong", "name", "vendor", "scope", "tc", "kind", "floor")},
                "batch": f"{number}차", "order": order_after(db, same[-1])}
        put("equip", item["id"], item)
        return {"id": item["id"], "batch": item["batch"]}

    return change("차수 추가", edit)


def paste_equips(body):
    """표에 붙여넣은 여러 줄. 한 번에 저장해 되돌리기도 한 번. 목록에 없는 종류·층은 추가."""
    rows = body.get("rows")
    if not isinstance(rows, list) or not rows or len(rows) > 500:
        raise AppError("붙여넣을 줄은 500줄까지예요.")

    def edit(db, put):
        meta = sched_meta(db)
        before = dumps(meta)
        anchor = live_equip(db, body["after"]) if body.get("after") else None
        added = 0
        for number, row in enumerate(rows, 1):
            if not isinstance(row, dict) or not isinstance(row.get("set"), dict):
                raise AppError("붙여넣은 내용을 읽지 못했어요.")
            values = dict(row["set"])
            for key, group in (("kind", "kinds"), ("floor", "floors")):
                if key in values:
                    name = floor_name(values[key]) if key == "floor" else clean_text(values[key], 40)
                    name = "" if name == "미지정" else name
                    values[key] = name
                    if name and name not in meta[group]:
                        meta[group] = place_floor(meta[group], name) if key == "floor" else [*meta[group], name]
            if row.get("id"):
                item = json.loads(dumps(live_equip(db, row["id"])))
            else:
                item = new_equip(db)
                if anchor:
                    item["order"] = order_after(db, anchor)
                added += 1
            try:
                apply_equip(item, values, meta)
            except AppError as error:
                raise AppError(f"붙여넣은 {number}번째 줄: {error}")
            remark = str(row.get("note") or "").replace("\r", "").strip()[:2000]
            if remark and all(n["text"] != remark for n in item["notes"]):
                item["notes"].insert(0, {"id": secrets.token_hex(4), "date": date.today().isoformat(),
                                         "text": remark, "created": now_text()})
            put("equip", item["id"], item)
            if not row.get("id"):
                anchor = item
        if dumps(meta) != before:
            put("equipmeta", "meta", meta)
        return {"added": added, "changed": len(rows) - added}

    return change("장비 붙여넣기", edit)


def copy_equip(body):
    """full: 줄을 그대로 한 번 더(수량·예정 날짜 포함, 완료일과 비고는 빼고).
    아니면 같은 장비를 다른 층에: 이름·업체 같은 글자만 옮기고 수량·T/C·날짜·비고는 비움."""
    full = body.get("full") is True

    def edit(db, put):
        old = live_equip(db, body.get("id"))
        keys = [key for key in (*SCHED_TEXTS, "kind") if full or key not in ("qty", "tc")]
        item = {**new_equip(db), **{key: old[key] for key in keys}, "floor": old["floor"], "order": order_after(db, old)}
        if full:
            item.update(rq=old["rq"], av=old["av"], **{stage: slot(old[stage]["plan"]) for stage, _ in SCHED_STAGES})
        put("equip", item["id"], apply_equip(item, {"floor": body.get("floor", old["floor"])}, sched_meta(db)))
        return {"id": item["id"]}

    return change("장비 줄 복사" if full else "장비 복제", edit)


def delete_equip(body):
    def edit(db, put):
        item = live_equip(db, body.get("id"))
        put("equip", item["id"], {**item, "deleted": now_text()})

    change("장비 삭제", edit)
    return {}


def delete_equips(body):
    """여러 줄을 한 번에 삭제(되돌리기도 한 번). 백업에서 온 줄은 연결을 끊어 다시 불러올 수 있게 함."""
    ids = body.get("ids")
    if not isinstance(ids, list) or not ids or len(ids) > 5000:
        raise AppError("삭제할 장비가 없어요.")

    def edit(db, put):
        count = 0
        for item_id in dict.fromkeys(str(i) for i in ids):
            item = read_item(db, "equip", item_id)
            if item and not item.get("deleted"):
                put("equip", item_id, {**item, "deleted": now_text(), "src": ""})
                count += 1
        if not count:
            raise AppError("이미 삭제된 장비예요.")
        return {"count": count}

    return change("장비 일괄 삭제", edit)


def delete_old_modules(body=None):
    """이전 버전의 Module 화면에서 저장한 자료 삭제."""
    def edit(db, put):
        count = 0
        for item in all_items(db, "module"):
            if not item.get("deleted"):
                put("module", item["id"], {**item, "deleted": now_text()})
                count += 1
        if not count:
            raise AppError("남아 있는 이전 Module 자료가 없어요.")
        return {"count": count}

    return change("이전 Module 자료 삭제", edit)


def equip_note(body):
    """비고 한 건 추가·수정·삭제. 날짜를 붙여 계속 쌓음."""
    note_id = str(body.get("noteId") or "")
    text = str(body.get("text") or "").replace("\r", "").strip()[:2000]

    def edit(db, put):
        item = json.loads(dumps(live_equip(db, body.get("id"))))
        old = next((n for n in item["notes"] if n["id"] == note_id), None)
        if note_id and old is None:
            raise AppError("이미 지운 비고예요.")
        if body.get("remove"):
            if old is None:
                raise AppError("지울 비고가 없어요.")
            item["notes"].remove(old)
        else:
            if not text:
                raise AppError("비고 내용을 적어 주세요.")
            day = clean_date(body.get("date")) or date.today().isoformat()
            if old:
                old.update(text=text, date=day)
            else:
                item["notes"].append({"id": secrets.token_hex(4), "date": day, "text": text, "created": now_text()})
        item["notes"].sort(key=lambda n: (n["date"], n["created"]), reverse=True)
        put("equip", item["id"], item)

    change("비고 삭제" if body.get("remove") else "비고 저장", edit)
    return {}


def equip_meta(body):
    """종류·층 추가/이름 바꾸기/삭제/순서, 숨길 열. 지운 종류·층의 장비는 지우지 않고 '미지정'으로."""
    action = body.get("action")
    if action == "columns":
        hidden = body.get("hidden")
        if not isinstance(hidden, list):
            raise AppError("열 설정을 다시 해 주세요.")
        allowed = [key for key, _ in SCHED_COLUMNS if key != "name"]
        with LOCK, database() as db:
            with db:
                write_item(db, "equipmeta", "meta", {**sched_meta(db), "hidden": [k for k in allowed if k in hidden]})
            backup(db)
        return {}
    what = body.get("what")
    if what not in ("kind", "floor") or action not in ("add", "rename", "delete", "move"):
        raise AppError("알 수 없는 설정이에요.")
    group, label = ("kinds", "종류") if what == "kind" else ("floors", "층")
    tidy = floor_name if what == "floor" else lambda v: clean_text(v, 40)
    name = str(body.get("name") or "")

    def edit(db, put):
        meta = sched_meta(db)
        names = list(meta[group])
        if action == "add":
            fresh = tidy(name)
            if not fresh:
                raise AppError(f"{label} 이름을 적어 주세요.")
            if fresh in names:
                raise AppError(f"이미 있는 {label}이에요.")
            names = place_floor(names, fresh) if what == "floor" else [*names, fresh]
        else:
            if name not in names:
                raise AppError(f"목록에 없는 {label}이에요.")
            at = names.index(name)
            if action == "move":
                to = max(0, min(len(names) - 1, at + (1 if body.get("to") == 1 else -1)))
                names.insert(to, names.pop(at))
            else:
                fresh = tidy(body.get("to")) if action == "rename" else ""
                if action == "rename":
                    if not fresh:
                        raise AppError(f"새 {label} 이름을 적어 주세요.")
                    if fresh == name:
                        return
                    if fresh in names:   # 같은 이름이 있으면 하나로 합침
                        names.pop(at)
                    else:
                        names[at] = fresh
                else:
                    names.pop(at)
                for item in all_items(db, "equip"):
                    if item[what] == name:
                        put("equip", item["id"], {**item, what: fresh})
                if what == "floor":
                    move_slab(db, put, name, fresh)
        put("equipmeta", "meta", {**meta, group: names})

    change(f"{label} " + {"add": "추가", "rename": "이름 변경", "delete": "삭제", "move": "순서 변경"}[action], edit)
    return {}


# ---- 기계설치 통합의 백업에서 채우기
def child_nodes(node):
    return [c for c in node.get("ch") or [] if isinstance(c, dict)]


def floor_name(value):
    text = "".join(str(value or "").split()).upper()
    if re.fullmatch(r"(B1F?|지하1?층?)", text):
        return "B1F"
    match = re.fullmatch(r"(\d)(F|층)?", text)
    if match:
        return match.group(1) + "F"
    if re.match(r"(R|RF|R/F|옥상|지붕)", text):
        return "RF"
    return clean_text(value, 40)


def floor_rank(name):
    """층의 높이. B1F < 1F < 2F < … < RF. 직접 지은 다른 이름은 None."""
    match = re.fullmatch(r"(B?)(\d{1,2})F", name)
    if match:
        return -int(match.group(2)) if match.group(1) else int(match.group(2))
    return 1000 if name == "RF" else None


def place_floor(floors, fresh):
    """새 층을 높이 순서 자리에 넣은 목록. 위에서부터 적어 둔 목록은 그 방향을 따르고, 높이를 모르는 이름은 맨 뒤."""
    rank = floor_rank(fresh)
    ranks = [r for r in map(floor_rank, floors) if r is not None]
    steps = [b > a for a, b in zip(ranks, ranks[1:])]
    down = steps.count(False) > steps.count(True)
    if rank is not None:
        for at, name in enumerate(floors):
            other = floor_rank(name)
            if other is not None and (other < rank if down else other > rank):
                return [*floors[:at], fresh, *floors[at:]]
    return [*floors, fresh]


def tidy_floors(floors):
    """아래층부터 적은 목록에서 RF 뒤에 있는 숫자 층만 제자리로. 그 밖의 순서는 그대로."""
    if "RF" not in floors:
        return floors
    at = floors.index("RF")
    below = [r for r in map(floor_rank, floors[:at]) if r is not None]
    if not below or below != sorted(below):   # RF를 맨 위에 두는 식으로 직접 정한 순서는 건드리지 않음
        return floors
    late = [name for name in floors[at + 1:] if floor_rank(name) not in (None, 1000)]
    result = [name for name in floors if name not in late]
    for name in late:
        result = place_floor(result, name)
    return result


def source_slot(node, key):
    plan, actual = (str((node.get(part) or {}).get(key) or "").strip() for part in ("p", "a"))
    if "-" in (plan, actual):
        return slot("-")
    return slot(real_date(plan), real_date(actual))


def combine(slots):
    """여러 Module·Tag 를 한 줄로: 모두 끝나야 완료, 아니면 남은 것 중 가장 빠른 예정일."""
    used = [s for s in slots if s["plan"] != "-"]
    if not used:
        return slot("-") if slots else slot()
    if all(s["actual"] for s in used):
        return slot(max(s["plan"] for s in used), max(s["actual"] for s in used))
    return slot(min((s["plan"] for s in used if s["plan"] and not s["actual"]), default=""))


# 기계설치 통합의 종류 이름과, 이름으로 종류를 정하는 순서
SOURCE_KINDS = {"tank": "Tank", "pump": "Pump", "agit": "교반기", "hvac": "공조 팬", "blower": "블로워",
                "odor": "탈취설비", "filter": "멤브레인/필터", "other": "기타"}
KIND_RULES = (("agit", r"교반|agitator|mixer|믹서|스크레이퍼|스크래퍼|scraper|scrapper|레이크|rake"), ("pump", r"펌프|pump"),
              ("other", r"열교환|교환기|exchanger|(^|[^a-z])hx([^a-z]|$)"), ("hvac", r"공조|환기|급기|ahu|ehp|fcu|hvac|에어컨"),
              ("odor", r"탈취|배기|스크러버|scrubber|deodor|미스트|세퍼레이터|separator|에어\s*히터|air\s*heater|활성탄|흡착"),
              ("other", r"열교환|교환기|exchanger|(^|[^a-z])hx([^a-z]|$)|히터|heater|냉각기|cooler|쿨러|응축기|condenser|증발기|evaporator"),
              ("blower", r"블로워|blower|송풍기"), ("hvac", r"팬|fan"), ("filter", r"필터|filter|멤브레인|membrane|스트레이너|strainer|여과"),
              ("tank", r"탱크|tank|저장조|수조|vessel|용기|silo|사일로|드럼|drum|호퍼|hopper"))
# 이름이 이러면 백업에 적힌 종류보다 먼저 (Pump·교반기는 제외: "필터프레스 공급펌프"는 Pump)
MY_RULES = (("탈취설비", r"(?<![a-z])a[./\-]?\s?c[.\-]?\s*(필터|filter)|에이\s*씨\s*필터|activated\s*carbon|활성탄"),
            ("탈수기", r"탈수기|데[칸캔]터|decanter|필터\s*프레스|filter\s*press|(벨트|스크류|belt|screw)\s*(프레스|press)|dewater(er|ing\s*(machine|unit|equipment))"))


def kind_of(row):
    name = str(row.get("n") or "")
    key = str(row.get("ty") or "")
    guess = next((k for k, rule in KIND_RULES if re.search(rule, name, re.I)), "other")
    if guess not in ("agit", "pump"):
        mine = next((k for k, rule in MY_RULES if re.search(rule, name, re.I)), "")
        if mine:
            return mine
    return SOURCE_KINDS[key if key in SOURCE_KINDS else guess]


def asked_day(modules):
    """입고요청일: 아직 안 들어온 Module·Tag 것 중 가장 빠른 날, 모두 들어왔으면 전체 중 가장 빠른 날."""
    def days(chosen):
        found = []
        for node in chosen:
            for part in (node, *child_nodes(node)):
                found.append(real_date(part.get("rq")))
        return [d for d in found if d]

    waiting = days([m for m in modules if not source_slot(m, "si")["actual"]])
    return min(waiting or days(modules), default="")


def sched_sources(equip):
    """장비 한 개 × 층 하나 = 한 줄."""
    result = []
    for row in equip:
        if not isinstance(row, dict):
            continue
        name = clean_text(row.get("n") or row.get("mr"), 120) or "(기자재명 없음)"
        floors = child_nodes(row)
        for floor in floors or [row]:
            modules = (child_nodes(floor) if floors else []) or [floor]
            leaves = [leaf for m in modules for leaf in (child_nodes(m) or [m])]
            remark = [str(n.get("o") or "").strip() for n in ([row, floor] if floors else [row])]
            result.append({
                "src": f"{row.get('id') or name}|{(floor.get('id') or floor.get('nm') or '') if floors else ''}",
                "kind": kind_of(row), "floor": floor_name(floor.get("nm")) if floors else "", "name": name,
                **{key: clean_text(row.get(source), SCHED_TEXTS[key][1])
                   for key, source in (("vendor", "v"), ("scope", "sc"))},
                "gong": gong_name(row.get("g")),
                "rq": asked_day(modules) or real_date(floor.get("rq")) or real_date(row.get("rq")),
                "fi": combine([source_slot(leaf, "fi") for leaf in leaves]),
                "si": combine([slot("-") if m.get("vd") else source_slot(m, "si") for m in modules]),
                "remark": "\n".join(dict.fromkeys(r for r in remark if r))[:1500]})
    return result


def import_equips(body):
    """백업에서 장비 목록 채우기. 새 줄은 추가하고, 이미 있는 줄은 빈칸만 채움."""
    try:
        data = json.loads(str(body.get("text") or "").lstrip("﻿"))
        if data.get("app") != "O5L-milestone" or not isinstance(data.get("equip"), list):
            raise ValueError
    except (ValueError, AttributeError):
        raise AppError("기계설치의 [백업 저장] 파일이 아니에요.")
    sources = sched_sources(data["equip"])
    result = {"added": 0, "filled": 0, "same": 0, "removed": 0, "total": len(sources)}

    def edit(db, put):
        meta = sched_meta(db)
        known = all_items(db, "equip")
        by_source = {i["src"]: i for i in known if i["src"]}
        manual = {(i["floor"], i["name"].lower()): i for i in known if not i["src"] and not i["deleted"]}
        used = set()
        order = next_order(db, "equip")
        for source in sources:
            old = by_source.get(source["src"]) or manual.get((source["floor"], source["name"].lower()))
            if old and old["id"] in used:
                old = None
            if old is None:
                item = {**new_equip(db), **{k: v for k, v in source.items() if k != "remark"}, "order": order + result["added"]}
                if source["remark"]:
                    item["notes"] = [{"id": secrets.token_hex(4), "date": date.today().isoformat(),
                                      "text": "기계설치 비고: " + source["remark"], "created": now_text()}]
                result["added"] += 1
            else:
                used.add(old["id"])
                if old["deleted"]:
                    result["removed"] += 1
                    continue
                item = {**old, "src": old["src"] or source["src"]}
                for key in (*SCHED_TEXTS, "kind", "floor", "rq"):
                    if not item[key]:
                        item[key] = source.get(key, "")
                for stage, _ in SCHED_STAGES:
                    if item[stage] == slot():
                        item[stage] = source[stage]
                changed = {k: v for k, v in item.items() if k != "src"} != {k: v for k, v in old.items() if k != "src"}
                result["filled" if changed else "same"] += 1
            for key, group in (("kind", "kinds"), ("floor", "floors")):
                if item[key] and item[key] not in meta[group]:
                    meta[group] = place_floor(meta[group], item[key]) if key == "floor" else [*meta[group], item[key]]
            if put:
                put("equip", item["id"], item)
        if put:
            put("equipmeta", "meta", meta)

    if body.get("apply"):
        change("기계설치 백업에서 채우기", edit)
    else:
        with LOCK, database() as db:
            edit(db, None)
    return result


# ---------------------------------------------------------------- 이슈
ISSUE_FIELDS = (("vendor", "업체"), ("floor", "층"), ("location", "위치"),
                ("category", "분류"), ("cause", "원인"), ("owner", "담당"), ("action", "조치"))
ISSUE_PRIORITY = {"high": 5, "normal": 0, "low": 1}
ISSUE_LINE = re.compile(r"\s*(상태|%s)\s*[:：](.*)" % "|".join(label for _, label in ISSUE_FIELDS))


def clean_detail(value):
    """상세 내용. """
    lines = [line.rstrip() for line in str(value or "").replace("\r", "").split("\n")]
    return "\n".join("· " + line.strip() if ISSUE_LINE.fullmatch(line) else line for line in lines).strip()[:3000]


# ---- 화면에서 하는 수정
def next_issue_number(db):
    # 비어 있는 가장 작은 번호. 삭제해서 빈 번호는 다시 씀 (안전품질과 같음)
    used = {i["no"] for i in all_items(db, "issue") if not i.get("deleted")}
    number = 1
    while number in used:
        number += 1
    return number


def issue_label(item):
    return f"이슈-{item['no']}"


def new_issue(db):
    return {"id": secrets.token_hex(6), "no": next_issue_number(db), "created": now_text(), "deleted": "", "remoteGone": False,
            "occurred": date.today().isoformat(),
            "order": next_order(db, "issue", top=True), "title": "", "due": "", "urgency": "normal",
            "status": "open", "doneAt": "", "detail": "", "files": [], "loss": [], **{key: "" for key, _ in ISSUE_FIELDS}}


def live_issue(db, item_id):
    item = read_item(db, "issue", str(item_id or ""))
    if item is None or item.get("deleted"):
        raise AppError("삭제됐거나 없는 이슈예요.")
    return item


# ---- 고르는 목록: 분류·원인 주체(설정 > 이슈), 근거 종류(설정 > 안전품질)
# 이름: (저장 이름, 화면 이름, 처음 값, 이 값을 쓰는 자료)
ISSUE_CHOICES = {"category": ("categories", "분류", ("간섭", "안전", "품질", "자재", "도면", "기계"), "issue"),
                 "cause": ("causes", "원인 주체", ("시공사", "발주처", "설계", "타공종", "자재 공급"), "issue"),
                 "basis": ("bases", "근거 종류", ("안전 절차서", "산업안전보건법", "산업안전보건기준에 관한 규칙", "근로기준법",
                                              "계약서·특기시방서", "발주처 지침", "기타"), "safety")}


def issue_choices(db):
    saved = read_item(db, "issuemeta", "meta") or {}
    return {"id": "meta", **{group: saved.get(group, list(default)) for group, _, default, _ in ISSUE_CHOICES.values()}}


def issue_meta(body):
    """목록 추가·이름 바꾸기·삭제·순서. 이름을 바꾸면 그 이름을 쓴 자료도 바꾸고, 삭제해도 적어 둔 값은 남김."""
    what, action = body.get("what"), body.get("action")
    if what not in ISSUE_CHOICES or action not in ("add", "rename", "delete", "move"):
        raise AppError("알 수 없는 설정이에요.")
    group, label, _, kind = ISSUE_CHOICES[what]
    name = clean_text(body.get("name"), 40)

    def edit(db, put):
        meta = issue_choices(db)
        names = list(meta[group])
        if action == "add":
            if not name:
                raise AppError(f"{label} 이름을 적어 주세요.")
            if name in names:
                raise AppError(f"이미 있는 {label}예요.")
            names.append(name)
        else:
            if name not in names:
                raise AppError(f"목록에 없는 {label}예요.")
            at = names.index(name)
            if action == "move":
                names.insert(max(0, min(len(names) - 1, at + (1 if body.get("to") == 1 else -1))), names.pop(at))
            elif action == "delete":
                names.pop(at)
            else:
                fresh = clean_text(body.get("to"), 40)
                if not fresh:
                    raise AppError(f"새 {label} 이름을 적어 주세요.")
                if fresh == name:
                    return
                if fresh in names:   # 같은 이름이 있으면 하나로 합침
                    names.pop(at)
                else:
                    names[at] = fresh
                for item in all_items(db, kind):
                    if item.get(what) == name:
                        put(kind, item["id"], {**item, what: fresh})
        put("issuemeta", "meta", {**meta, group: names})

    change(f"{label} " + {"add": "추가", "rename": "이름 변경", "delete": "삭제", "move": "순서 변경"}[action], edit)
    return {}


def save_issue(body):
    item_id = str(body.get("id") or "")
    values = {}
    if "title" in body or not item_id:
        values["title"] = clean_text(body.get("title"))
        if not values["title"]:
            raise AppError("이슈 내용을 입력해 주세요.")
    if "due" in body:
        values["due"] = clean_date(body.get("due"))
    if "occurred" in body:
        values["occurred"] = clean_date(body.get("occurred"))
    for key, allowed in (("urgency", ISSUE_PRIORITY), ("status", ("open", "doing", "done"))):
        if key in body:
            if body[key] not in allowed:
                raise AppError("알 수 없는 값이에요.")
            values[key] = body[key]
    for key, _ in ISSUE_FIELDS:
        if key in body:
            values[key] = clean_text(body.get(key), 500)
    if "detail" in body:
        values["detail"] = clean_detail(body.get("detail"))
    if "loss" in body:
        values["loss"] = clean_loss(body.get("loss"))

    def edit(db, put):
        old = live_issue(db, item_id) if item_id else new_issue(db)
        item = {**old, **values}
        item["occurred"] = item["occurred"] or item["created"][:10]   # 비우면 등록일
        item["doneAt"] = (item.get("doneAt") or date.today().isoformat()) if item["status"] == "done" else ""
        put("issue", item["id"], item)
        return {"id": item["id"]}

    return change("이슈 수정" if item_id else "이슈 등록", edit)


def issue_action(body):
    action = body.get("action")
    labels = {"delete": "이슈 삭제", "duplicate": "이슈 복제"}
    if action not in labels:
        raise AppError("알 수 없는 작업이에요.")

    def edit(db, put):
        item = live_issue(db, body.get("id"))
        if action == "delete":   # 기록을 남기기 위해 표시만 함
            put("issue", item["id"], {**item, "deleted": now_text()})
        else:
            fresh = new_issue(db)
            copied = {key: item[key] for key in ("due", "urgency", "detail", *(k for k, _ in ISSUE_FIELDS))}
            put("issue", fresh["id"], {**fresh, **copied, "title": (item["title"] + " (복사)")[:200]})

    change(labels[action], edit)
    return {}


# ---------------------------------------------------------------- 안전품질 조치 사실확인
# 안전팀·품질팀의 조치를 적고, 담당팀에 사실 여부를 확인받아 남기는 기록. 이 PC에 둡니다.
# 번호는 구분마다 따로 매깁니다. (안전-1, 품질-1) 내부 이름은 처음 만든 그대로 safety 입니다.
SAFETY_GROUP = {"safety": "안전", "quality": "품질"}
SAFETY_BASIS = {"yes": "있음", "no": "없음", "unknown": "미확인"}
SAFETY_STATE = {"none": "미요청", "asked": "확인중", "agreed": "확인 완료", "disputed": "이견 있음"}
SAFETY_LINES = (("vendor", 80), ("owner", 80), ("basis", 40), ("confirmer", 80))   # 한 줄 칸
SAFETY_BLOCKS = ("content", "basisDetail", "reply", "note")                       # 여러 줄 칸


def clean_block(value, limit=3000):
    """여러 줄 글. 줄 끝 공백과 앞뒤 빈 줄만 정리."""
    lines = [line.rstrip() for line in str(value or "").replace("\r", "").split("\n")]
    return "\n".join(lines).strip("\n")[:limit]


def safety_label(item):
    return f"{SAFETY_GROUP[item['group']]}-{item['no']}"


def safety_order(item):
    return list(SAFETY_GROUP).index(item["group"]), item["no"]


def next_number(db, group):
    # 그 구분에서 비어 있는 가장 작은 번호. 삭제했거나 다른 구분으로 옮겨 빈 번호는 다시 씀
    used = {r["no"] for r in all_items(db, "safety") if r["group"] == group and not r.get("deleted")}
    number = 1
    while number in used:
        number += 1
    return number


def number_taken(db, group, number, item_id):
    return any(r["group"] == group and r["no"] == number and r["id"] != item_id and not r.get("deleted")
               for r in all_items(db, "safety"))


def new_safety(db, group="safety"):
    return {"id": secrets.token_hex(6), "created": now_text(), "deleted": "", "group": group, "no": next_number(db, group), "past": [],
            "date": date.today().isoformat(), "hasBasis": "unknown", "confirm": "none", "askedAt": "", "confirmedAt": "", "files": [], "loss": [],
            **{key: "" for key, _ in SAFETY_LINES}, **{key: "" for key in SAFETY_BLOCKS}}


def live_safety(db, item_id):
    item = read_item(db, "safety", str(item_id or ""))
    if item is None or item.get("deleted"):
        raise AppError("삭제됐거나 없는 안전품질 기록이에요.")
    return item


# 추정 LOSS (참고용): 공수 = 인원 × (주간 + 연장×배수 + 야간×배수) ÷ 8, 금액 = 공수 × 1공수 단가.
# 직종 없이 적으면 전체 평균 단가.
# 특이한 경우는 내용과 금액을 직접 적는 줄을 씁니다.
# 단가와 배수는 기록할 때의 값을 줄마다 남겨, 설정을 바꿔도 지난 기록의 금액은 그대로입니다.
# PC 화면에서만 씁니다. 보고서·CSV·복사·태블릿 올리기에는 넣지 않습니다.
LOSS_ROWS = 20          # 기록 하나의 LOSS 줄 수
LOSS_ROLES = 40         # 설정의 직종 수
LOSS_RATE_LIMIT = 10_000_000
LOSS_AMOUNT_LIMIT = 1_000_000_000
LOSS_HOURS = (("day", "주간"), ("over", "연장"), ("night", "야간"))


def loss_rates(db):
    # overx·nightx: 연장·야간 시간에 곱하는 배수 (주간은 1)
    return {"id": "meta", "average": 0, "roles": [], "overx": 1.5, "nightx": 2, **(read_item(db, "lossrate", "meta") or {})}


def loss_number(value, word, limit, decimals=False):
    text = str("" if value is None else value).replace(",", "").strip()
    shape = r"[0-9]{1,10}(\.[0-9]{1,2})?" if decimals else r"[0-9]{1,10}"
    if not (re.fullmatch(shape, text) and 0 < float(text) <= limit):
        raise AppError(f"{word}은(는) 0보다 크고 {limit:,} 이하인 {'숫자' if decimals else '정수'}로 적어 주세요.")
    number = float(text)
    return int(number) if number == int(number) else number


def clean_loss(value):
    if not isinstance(value, list) or len(value) > LOSS_ROWS or not all(isinstance(row, dict) for row in value):
        raise AppError(f"LOSS는 {LOSS_ROWS}줄까지 적을 수 있어요.")
    given = lambda row, key: str("" if row.get(key) is None else row.get(key)).strip()
    rows = []
    for row in value:
        if "amount" in row:   # 직접 입력한 줄
            memo, amount = clean_block(row.get("memo"), 500), given(row, "amount")
            if not memo and not amount:
                continue
            if not amount:
                raise AppError("LOSS 직접 입력 줄에는 금액을 적어 주세요.")
            rows.append({"memo": memo, "amount": loss_number(amount, "LOSS 금액", LOSS_AMOUNT_LIMIT)})
            continue
        people = given(row, "people")
        typed = {key: given(row, key) for key, _ in LOSS_HOURS}
        if not people and not any(typed.values()):   # 아무것도 안 적은 줄은 버림
            continue
        hours = {key: 0 if re.fullmatch(r"(0(\.0{1,2})?)?", typed[key]) else loss_number(typed[key], f"LOSS {word} 시간", 9999, True)
                 for key, word in LOSS_HOURS}
        if not people or not any(hours.values()):
            raise AppError("LOSS는 인원과 시간을 모두 적어 주세요.")
        role = clean_text(row.get("role"), 40)
        if given(row, "rate") in ("", "0"):
            raise AppError(f"{role or '전체 평균'} 단가가 없어요. 단가를 적거나 [안전품질 설정]에 넣어 주세요.")
        rows.append({"role": role, "people": loss_number(people, "LOSS 인원", 9999),
                     "rate": loss_number(row.get("rate"), "1공수 단가", LOSS_RATE_LIMIT), **hours,
                     "overx": loss_number(row.get("overx"), "연장 배수", 10, True),
                     "nightx": loss_number(row.get("nightx"), "야간 배수", 10, True)})
    return rows


def save_loss_rates(body):
    """평균·직종별 1공수 단가와 연장·야간 배수를 한꺼번에 저장."""
    def rate(value, word):
        return 0 if str(value or "").replace(",", "").strip() in ("", "0") else loss_number(value, word, LOSS_RATE_LIMIT)

    sent = body.get("roles")
    if not isinstance(sent, list) or len(sent) > LOSS_ROLES or not all(isinstance(row, dict) for row in sent):
        raise AppError(f"직종은 {LOSS_ROLES}개까지예요.")
    meta = {"id": "meta", "average": rate(body.get("average"), "평균 단가"),
            "overx": loss_number(body.get("overx", 1.5), "연장 배수", 10, True),
            "nightx": loss_number(body.get("nightx", 2), "야간 배수", 10, True)}
    roles = []
    for row in sent:
        name = clean_text(row.get("name"), 40)
        price = rate(row.get("rate"), "직종 단가")
        if not name and not price:
            continue
        if not name or not price:
            raise AppError("직종 이름과 단가를 모두 적어 주세요.")
        if any(r["name"] == name for r in roles):
            raise AppError(f"같은 직종이 두 번 있어요: {name}")
        roles.append({"name": name, "rate": price})

    change("LOSS 단가 설정", lambda db, put: put("lossrate", "meta", {**meta, "roles": roles}))
    return {}


def safety_values(body, new):
    """받은 칸만 확인해 저장할 모양으로."""
    values = {}
    if "loss" in body:
        values["loss"] = clean_loss(body.get("loss"))
    if "date" in body:
        values["date"] = clean_date(body.get("date"))
        if not values["date"]:
            raise AppError("날짜를 입력해 주세요.")
    for key in ("askedAt", "confirmedAt"):
        if key in body:
            values[key] = clean_date(body.get(key))
    for key, allowed in (("group", SAFETY_GROUP), ("hasBasis", SAFETY_BASIS), ("confirm", SAFETY_STATE)):
        if key in body:
            if body[key] not in allowed:
                raise AppError("알 수 없는 값이에요.")
            values[key] = body[key]
    for key, limit in SAFETY_LINES:
        if key in body:
            values[key] = clean_text(body.get(key), limit)
    for key in SAFETY_BLOCKS:
        if key in body:
            values[key] = clean_block(body.get(key))
    if ("content" in body or new) and not values.get("content"):
        raise AppError("조치 내용을 입력해 주세요.")
    return values


def safety_merge(db, old, values, typed=""):
    """기존 기록에 바꾼 칸을 얹고 번호와 요청일·확인일을 맞춤."""
    item = {**old, **values}
    if item["group"] != old["group"]:   # 구분을 바꾸면 그 구분의 번호. 전에 쓰던 번호가 있으면 되돌려 줌
        kept = dict(old["past"])
        number = kept.pop(item["group"], 0)
        if not number or number_taken(db, item["group"], number, item["id"]):
            number = next_number(db, item["group"])
        kept[old["group"]] = old["no"]
        item.update(no=number, past=[[kind, value] for kind, value in kept.items()])
    if typed:
        number = int(typed)
        if number_taken(db, item["group"], number, item["id"]):
            raise AppError(f"이미 있는 번호예요: {SAFETY_GROUP[item['group']]}-{number}")
        item["no"] = number
    today = date.today().isoformat()
    if item["confirm"] == "none":
        item["askedAt"] = item["confirmedAt"] = ""
    elif item["confirm"] == "asked":
        item["askedAt"], item["confirmedAt"] = item["askedAt"] or today, ""
    else:   # 확인 완료·이견 있음: 답을 새로 받은 날을 남김
        if item["confirm"] != old["confirm"] and "confirmedAt" not in values:
            item["confirmedAt"] = today
        item["confirmedAt"] = item["confirmedAt"] or today
    return item


def save_safety(body):
    item_id = str(body.get("id") or "")
    values = safety_values(body, not item_id)
    typed = str(body.get("no") or "").strip()
    if typed and not (re.fullmatch(r"[0-9]{1,6}", typed) and int(typed)):
        raise AppError("번호는 1 이상의 숫자로 적어 주세요.")

    def edit(db, put):
        old = live_safety(db, item_id) if item_id else new_safety(db, values.get("group", "safety"))
        item = safety_merge(db, old, values, typed)
        put("safety", item["id"], item)
        return {"id": item["id"], "no": item["no"], "label": safety_label(item)}

    return change("안전품질 기록 수정" if item_id else "안전품질 기록 등록", edit)


def safety_action(body):
    action = body.get("action")
    labels = {"delete": "안전품질 기록 삭제", "duplicate": "안전품질 기록 복제"}
    if action not in labels:
        raise AppError("알 수 없는 작업이에요.")

    def edit(db, put):
        item = live_safety(db, body.get("id"))
        if action == "delete":   # 기록을 남기기 위해 표시만 함
            put("safety", item["id"], {**item, "deleted": now_text()})
        else:   # 담당팀 확인 내용은 복제하지 않음
            fresh = new_safety(db, item["group"])
            copied = {key: item[key] for key in ("date", "vendor", "owner", "hasBasis", "basis", "basisDetail", "note")}
            put("safety", fresh["id"], {**fresh, **copied, "content": (item["content"] + " (복사)")[:3000]})

    change(labels[action], edit)
    return {}


# ---------------------------------------------------------------- 증빙 파일 (이슈·안전품질)
# 고른 파일을 저장 폴더의 evidence 아래에 복사해 둡니다. 원본을 옮기거나 지워도 남습니다.
# 목록에서 빼도 파일은 지우지 않아, Ctrl+Z로 되살릴 수 있습니다.
def live_diary(db, item_id):
    item = read_item(db, "diary", str(item_id or ""))
    if item is None:
        raise AppError("삭제됐거나 없는 일지 기록이에요.")
    return item


EVIDENCE_KINDS = {"issue": ("이슈", live_issue), "safety": ("안전품질", live_safety), "diary": ("업무일지", live_diary)}
# 열었을 때 프로그램이 실행되지 않는 사진·문서·녹음 형식만 받음
EVIDENCE_TYPES = frozenset("jpg jpeg png gif bmp webp heic tif tiff pdf doc docx xls xlsx ppt pptx hwp hwpx txt csv "
                           "msg eml zip dwg dxf mp4 mov avi m4a mp3 wav".split())
EVIDENCE_LIMIT = 50 * 1024 * 1024         # 파일 하나
EVIDENCE_COUNT = 30                       # 기록 하나에 붙이는 파일 수
EVIDENCE_PACK_LIMIT = 300 * 1024 * 1024   # 한 번에 묶어 받는 크기


def evidence_kind(kind):
    if kind not in EVIDENCE_KINDS:
        raise AppError("알 수 없는 항목이에요.")
    return EVIDENCE_KINDS[kind]


def evidence_folder(kind, item_id):
    return DATA / "evidence" / kind / item_id


def evidence_name(value):
    """윈도우에서 쓸 수 있는 파일 이름. 길면 확장자를 남기고 줄임."""
    name = re.split(r"[\\/]", str(value or ""))[-1]
    name = re.sub(r'[<>:"|?*\x00-\x1f\x7f]', "_", name).strip().rstrip(". ")
    stem, dot, ending = name.rpartition(".")
    if not dot or ending.lower() not in EVIDENCE_TYPES:
        raise AppError(f"'{name[:60] or '이름 없는 파일'}'은 붙일 수 없는 형식이에요. 사진·PDF·오피스·한글·메일·압축·녹음·영상 파일만 됩니다.")
    return f"{stem[:100].strip() or '파일'}.{ending}"


def add_evidence(kind, item_id, name, length, stream):
    word, live = evidence_kind(kind)
    name = evidence_name(name)
    if length <= 0:
        raise AppError(f"'{name}'은 빈 파일이에요.")
    if length > EVIDENCE_LIMIT:
        raise AppError(f"'{name}'이 너무 커요. 한 파일은 {EVIDENCE_LIMIT // 1024 // 1024}MB까지예요.")
    with LOCK, database() as db:
        item = live(db, item_id)
    file_id = secrets.token_hex(4)
    folder = evidence_folder(kind, item["id"])
    final = folder / f"{file_id}_{name}"
    part = folder / f"{file_id}.part"
    saved = False
    try:
        try:
            folder.mkdir(parents=True, exist_ok=True)
            with open(part, "wb") as out:
                left = length
                while left:
                    piece = stream.read(min(left, 1 << 20))
                    if not piece:
                        raise AppError(f"'{name}'을 끝까지 받지 못했어요. 다시 해 주세요.")
                    out.write(piece)
                    left -= len(piece)
            part.replace(final)
        except OSError:
            log_error()
            raise AppError(f"'{name}'을 저장하지 못했어요. 저장 공간과 보안 프로그램을 확인해 주세요.")
        entry = {"id": file_id, "name": name, "stored": final.name, "size": length, "added": now_text()}

        def edit(db, put):
            current = live(db, item["id"])
            if len(current["files"]) >= EVIDENCE_COUNT:
                raise AppError(f"증빙 파일은 한 건에 {EVIDENCE_COUNT}개까지예요.")
            put(kind, current["id"], {**current, "files": [*current["files"], entry]})
            return {"file": entry}

        result = change(f"{word} 증빙 추가", edit)
        saved = True
        return result
    finally:
        if not saved:
            part.unlink(missing_ok=True)
            final.unlink(missing_ok=True)


def find_evidence(item, file_id):
    entry = next((f for f in item["files"] if f["id"] == file_id), None)
    if entry is None:
        raise AppError("목록에 없는 증빙 파일이에요.")
    return entry


def remove_evidence(body):
    kind = body.get("kind")
    word, live = evidence_kind(kind)

    def edit(db, put):
        item = live(db, body.get("id"))
        entry = find_evidence(item, body.get("fileId"))
        put(kind, item["id"], {**item, "files": [f for f in item["files"] if f != entry]})

    change(f"{word} 증빙 빼기", edit)
    return {}


def open_evidence(body):
    """파일 번호가 있으면 그 파일, 없으면 그 기록의 증빙 폴더를 엽니다."""
    kind = body.get("kind")
    _, live = evidence_kind(kind)
    with LOCK, database() as db:
        item = live(db, body.get("id"))
    folder = evidence_folder(kind, item["id"])
    if body.get("fileId"):
        entry = find_evidence(item, body.get("fileId"))
        target = folder / entry["stored"]
        evidence_name(entry["stored"])
        if not target.is_file():
            raise AppError(f"'{entry['name']}' 파일이 저장 폴더에 없어요. 지워졌거나 옮겨졌을 수 있어요.")
    else:
        target = folder
        target.mkdir(parents=True, exist_ok=True)
    try:
        launch(str(target))
    except OSError:
        raise AppError("열지 못했어요. 이 형식을 여는 프로그램이 있는지 확인해 주세요.")
    return {}


def folder_word(value, limit=40):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(value))[:limit].strip().rstrip(". ")


def pack_evidence(body):
    """보이는 기록의 증빙 파일을 기록별 폴더로 나눠 압축 한 개로."""
    kind = body.get("kind")
    word, _ = evidence_kind(kind)
    ids = body.get("ids")
    if not isinstance(ids, list):
        raise AppError("묶을 기록이 없어요.")
    with LOCK, database() as db:
        found = [read_item(db, kind, str(i)) for i in ids[:3000]]
    chosen = [i for i in found if i and not i.get("deleted") and i["files"]]
    if not chosen:
        raise AppError("보이는 기록에 증빙 파일이 없어요.")
    total = sum(f["size"] for i in chosen for f in i["files"])
    if total > EVIDENCE_PACK_LIMIT:
        raise AppError(f"증빙 파일이 모두 {total // 1024 // 1024}MB라서 한 번에 묶을 수 없어요. 협력사 등으로 목록을 좁혀 주세요.")
    if kind == "safety":
        chosen.sort(key=lambda i: (i["date"], safety_order(i)))
    elif kind == "diary":
        chosen.sort(key=lambda i: (i.get("pjt", ""), i["date"], i.get("created", "")))
    buffer, lines = io.BytesIO(), []
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for number, item in enumerate(chosen, 1):
            if kind == "diary":
                first = " ".join(item["text"].split("\n")[0].split())
                title = f"{item['date']} {first[:30]}"
                about = " · ".join(v for v in (item.get("pjt", ""), first[:100]) if v)
            elif kind == "safety":
                title = f"{safety_label(item)} {item['date']} {item['vendor']}"
                about = " ".join(item["content"].split())[:100]
            else:
                title = f"{issue_label(item)} {item['title']}"
                about = " · ".join(v for v in (item["vendor"], item["title"]) if v)
            folder, used = folder_word(title), set()
            lines += [f"[{folder}]", about]
            for entry in item["files"]:
                stem, _, ending = entry["name"].rpartition(".")
                name, again = entry["name"], 1
                while name.lower() in used:
                    again += 1
                    name = f"{stem} ({again}).{ending}"
                used.add(name.lower())
                source = evidence_folder(kind, item["id"]) / entry["stored"]
                if source.is_file():
                    archive.write(source, f"{folder}/{name}")
                    lines.append("  - " + name)
                else:
                    lines.append(f"  - {name} (저장 폴더에 파일이 없어 넣지 못함)")
            lines.append("")
        archive.writestr("목록.txt", ("\ufeff" + "\r\n".join(lines)).encode("utf-8"))
    return buffer.getvalue()


def file_names(item):
    return [f["name"] for f in item["files"]]


def evidence_line(item):
    names = file_names(item)
    return f"증빙 {len(names)}건: {', '.join(names)}" if names else ""


# ---------------------------------------------------------------- 이슈 PPT 보고서
# 추가 설치 없이 .pptx(압축된 XML)를 직접 만듭니다. 첫 장은 요약, 다음 장부터 이슈 목록입니다.
EMU = 12700                       # 1pt
SLIDE_W, SLIDE_H = 960 * EMU, 540 * EMU
PPT_FONT = "맑은 고딕"
NAVY, INK, GRAY, LINE, PALE = "1F3A5F", "1F2933", "6B7785", "C9D2DC", "EEF2F7"
RED, ORANGE, GREEN, PINK = "C00000", "C55A11", "2E7D32", "FDE4E4"
URGENCY_NAME = {"high": "긴급", "normal": "보통", "low": "낮음"}
STATUS_NAME = {"open": "미해결", "doing": "조치중", "done": "완료"}
LIST_COLUMNS = (("번호", 48, "ctr"), ("긴급도", 46, "ctr"), ("업체", 86, "l"), ("위치", 92, "l"), ("이슈 내용", 250, "l"),
                ("담당", 66, "ctr"), ("기한", 72, "ctr"), ("상태", 50, "ctr"), ("조치 내용", 206, "l"))
NS = ('xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
      'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
      'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"')
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
TYPE = "application/vnd.openxmlformats-officedocument."
XML_HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
EMPTY_TREE = ('<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
              '<p:grpSpPr/>')


def xml_text(value):
    value = re.sub("[^\t\n -퟿-�\U00010000-\U0010ffff]", "", str(value))
    return html.escape(value, quote=True)


def ppt_run(text, size, color=INK, bold=False):
    return (f'<a:r><a:rPr lang="ko-KR" altLang="en-US" sz="{int(size * 100)}" b="{int(bold)}" dirty="0">'
            f'<a:solidFill><a:srgbClr val="{color}"/></a:solidFill>'
            f'<a:latin typeface="{PPT_FONT}"/><a:ea typeface="{PPT_FONT}"/></a:rPr><a:t>{xml_text(text)}</a:t></a:r>')


def ppt_paragraphs(lines, align="l"):
    """lines: [(글, 크기, 색, 굵게)]"""
    return "".join(f'<a:p><a:pPr algn="{align}"/>{ppt_run(*line)}</a:p>' for line in lines) or "<a:p/>"


def shade(color, amount):
    """amount>0 밝게, <0 어둡게."""
    rgb = [int(color[i:i + 2], 16) for i in (0, 2, 4)]
    rgb = [round(c + (255 - c) * amount) if amount > 0 else round(c * (1 + amount)) for c in rgb]
    return "".join(f"{max(0, min(255, c)):02X}" for c in rgb)


def ppt_box(number, x, y, w, h, lines, fill=None, align="l", anchor="ctr", border=None, round_=0, shine=False, shadow=False):
    """round_: 둥근 모서리 정도(0~50000), shine: 위가 밝은 입체 그라데이션, shadow: 아래쪽 그림자"""
    if fill and shine:
        paint = ('<a:gradFill rotWithShape="1"><a:gsLst>'
                 f'<a:gs pos="0"><a:srgbClr val="{shade(fill, 0.28)}"/></a:gs><a:gs pos="100000"><a:srgbClr val="{shade(fill, -0.12)}"/></a:gs>'
                 '</a:gsLst><a:lin ang="5400000" scaled="0"/></a:gradFill>')
    else:
        paint = f'<a:solidFill><a:srgbClr val="{fill}"/></a:solidFill>' if fill else "<a:noFill/>"
    edge = (f'<a:ln w="9525"><a:solidFill><a:srgbClr val="{border}"/></a:solidFill></a:ln>' if border
            else "<a:ln><a:noFill/></a:ln>")
    glow = ('<a:effectLst><a:outerShdw blurRad="76200" dist="38100" dir="5400000" algn="t" rotWithShape="0">'
            '<a:srgbClr val="1F3A5F"><a:alpha val="32000"/></a:srgbClr></a:outerShdw></a:effectLst>') if shadow else ""
    shape = (f'<a:prstGeom prst="roundRect"><a:avLst><a:gd name="adj" fmla="val {int(round_)}"/></a:avLst></a:prstGeom>'
             if round_ else '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>')
    return (f'<p:sp><p:nvSpPr><p:cNvPr id="{number}" name="box{number}"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
            f'<p:spPr><a:xfrm><a:off x="{x * EMU}" y="{y * EMU}"/><a:ext cx="{w * EMU}" cy="{h * EMU}"/></a:xfrm>'
            f'{shape}{paint}{edge}{glow}</p:spPr>'
            f'<p:txBody><a:bodyPr wrap="square" lIns="91440" tIns="45720" rIns="91440" bIns="45720" anchor="{anchor}">'
            f'<a:noAutofit/></a:bodyPr><a:lstStyle/>{ppt_paragraphs(lines, align)}</p:txBody></p:sp>')


def ppt_cell(lines, align, fill):
    border = "".join(f'<a:{side} w="6350"><a:solidFill><a:srgbClr val="{LINE}"/></a:solidFill></a:{side}>'
                     for side in ("lnL", "lnR", "lnT", "lnB"))
    return (f'<a:tc><a:txBody><a:bodyPr/><a:lstStyle/>{ppt_paragraphs(lines, align)}</a:txBody>'
            f'<a:tcPr marL="50800" marR="50800" marT="38100" marB="38100" anchor="ctr">{border}'
            f'<a:solidFill><a:srgbClr val="{fill}"/></a:solidFill></a:tcPr></a:tc>')


def ppt_span(cell, count):
    """한 줄 전체를 쓰는 칸 (묶음 제목)."""
    first = ppt_cell(*cell).replace("<a:tc>", f'<a:tc gridSpan="{count}">', 1)
    rest = ppt_cell([("", 10, INK, False)], "l", cell[2]).replace("<a:tc>", '<a:tc hMerge="1">', 1)
    return first + rest * (count - 1)


def ppt_table(number, x, y, widths, rows):
    """rows: [(높이pt, [(줄 목록, 정렬, 바탕색)])]"""
    grid = "".join(f'<a:gridCol w="{w * EMU}"/>' for w in widths)
    body = "".join(f'<a:tr h="{int(height * EMU)}">'
                   + (ppt_span(cells[0], len(widths)) if len(cells) == 1 < len(widths) else "".join(ppt_cell(*cell) for cell in cells))
                   + "</a:tr>" for height, cells in rows)
    total = int(sum(height for height, _ in rows) * EMU)
    return (f'<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="{number}" name="table{number}"/>'
            '<p:cNvGraphicFramePr><a:graphicFrameLocks noGrp="1"/></p:cNvGraphicFramePr><p:nvPr/></p:nvGraphicFramePr>'
            f'<p:xfrm><a:off x="{x * EMU}" y="{y * EMU}"/><a:ext cx="{sum(widths) * EMU}" cy="{total}"/></p:xfrm>'
            '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table">'
            f'<a:tbl><a:tblPr firstRow="1"/><a:tblGrid>{grid}</a:tblGrid>{body}</a:tbl>'
            '</a:graphicData></a:graphic></p:graphicFrame>')


def text_units(text):
    return sum(1.0 if unicodedata.east_asian_width(c) in "WF" else 0.74 if c.isupper() or c in "@%&" else 0.56
               for c in text)


def wrap_text(text, width, size, limit):
    """칸 너비에 맞춰 줄을 나눔. limit 줄을 넘으면 …로 줄임."""
    room = max(1.0, (width - 9) / size)
    lines = []
    for part in str(text).split("\n"):
        line, used = "", 0.0
        for char in part:
            step = text_units(char)
            if line and used + step > room:
                cut = line.rfind(" ")
                if cut > len(line) * 0.5:
                    lines.append(line[:cut])
                    line = line[cut + 1:]
                else:
                    lines.append(line)
                    line = ""
                used = text_units(line)
            line, used = line + char, used + step
        if line.strip():
            lines.append(line)
    if len(lines) > limit:
        lines = lines[:limit]
        lines[-1] = lines[-1][:-1] + "…"
    return lines


def issue_late(issue, today):
    return issue["status"] != "done" and bool(issue["due"]) and issue["due"] < today


def list_row(number, issue, today):
    fill = "FFFFFF" if number % 2 else "F8FAFC"
    late = issue_late(issue, today)
    cells, tallest = [], 14.0
    for (name, width, align) in LIST_COLUMNS:
        size, color, bold, back = 9, INK, False, fill
        if name == "이슈 내용":
            blocks = [(issue["title"], 9.5, INK, True, 3),
                      (" · ".join(v for v in (f"발생 {issue['occurred'][5:].replace('-', '/')}", issue["category"], issue["cause"]) if v), 8, GRAY, False, 1),
                      (issue["detail"], 8, GRAY, False, 3), (evidence_line(issue), 8, NAVY, False, 2)]
        else:
            if name == "번호":
                value = issue_label(issue)
            elif name == "긴급도":
                value = URGENCY_NAME[issue["urgency"]]
                if issue["urgency"] == "high":
                    color, bold, back = RED, True, PINK
            elif name == "업체":
                value = issue["vendor"] or "-"
            elif name == "위치":
                value = " ".join(v for v in (issue["floor"], issue["location"]) if v) or "-"
            elif name == "담당":
                value = issue["owner"] or "-"
            elif name == "기한":
                value = issue["due"][5:].replace("-", "/") if issue["due"] else "-"
                if late:
                    days = (date.fromisoformat(today) - date.fromisoformat(issue["due"])).days
                    value, color, bold = f"{value}\n{days}일 지남", RED, True
            elif name == "상태":
                value = STATUS_NAME[issue["status"]]
                color = {"open": INK, "doing": ORANGE, "done": GREEN}[issue["status"]]
                if issue["status"] == "done" and issue["doneAt"]:
                    value += "\n" + issue["doneAt"][5:].replace("-", "/")
            else:
                value = issue["action"] or "-"
            blocks = [(value, size, color, bold, 6 if name == "조치 내용" else 4)]
        lines = [(line, s, c, b) for text, s, c, b, limit in blocks if text for line in wrap_text(text, width, s, limit)]
        tallest = max(tallest, sum(s * 1.25 for _, s, _, _ in lines))
        cells.append((lines, align, back))
    return tallest + 8, cells


def header_row(columns, height=22):
    return height, [([(name, 9.5, "FFFFFF", True)], "ctr", NAVY) for name in columns]


def fold_groups(ordered, limit):
    if limit and len(ordered) > limit:
        rest = [i for _, items in ordered[limit - 1:] for i in items]
        return ordered[:limit - 1] + [(f"그 외 {len(ordered) - limit + 1}곳", rest)]
    return ordered


def vendor_rows(chosen, today, limit=11):
    """업체별 건수. limit 곳을 넘으면 나머지를 한 줄로 묶음(None이면 모두)."""
    groups = {}
    for issue in chosen:
        groups.setdefault(issue["vendor"] or "(업체 미지정)", []).append(issue)

    def counts(items):
        return [sum(i["status"] != "done" for i in items), sum(i["status"] != "done" and i["urgency"] == "high" for i in items),
                sum(issue_late(i, today) for i in items), sum(i["status"] == "doing" for i in items),
                sum(i["status"] == "done" for i in items), len(items)]

    ordered = sorted(groups.items(), key=lambda g: (-counts(g[1])[0], -len(g[1]), g[0]))
    return [(name, counts(items)) for name, items in fold_groups(ordered, limit)] + [("합계", counts(chosen))]


def summary_slide(chosen, today, note):
    values = vendor_rows(chosen, today)
    total = values[-1][1]
    week = (date.fromisoformat(today) + timedelta(days=7)).isoformat()
    soon = sum(i["status"] != "done" and bool(i["due"]) and today <= i["due"] <= week for i in chosen)
    shapes, number = [], 10
    for index, (label, value, color) in enumerate((("미해결", total[0], NAVY), ("긴급", total[1], RED), ("기한 지남", total[2], RED),
                                                    ("7일 이내 기한", soon, ORANGE), ("조치중", total[3], ORANGE), ("완료", total[4], GREEN))):
        shapes.append(ppt_box(number, 24 + index * 153, 78, 147, 78,
                              [(label, 12, GRAY, False), (f"{value}건", 28, color, True)], fill="FFFFFF", align="ctr",
                              round_=9000, shadow=True, border="E1E7EE"))
        number += 1
    shapes.append(ppt_box(30, 24, 170, 400, 24, [("업체별 현황", 13, NAVY, True)]))
    widths = [270, 107, 107, 107, 107, 107, 107]
    rows = [header_row(("업체", "미해결", "긴급", "기한 지남", "조치중", "완료", "계"))]
    for index, (name, counts) in enumerate(values):
        final = index == len(values) - 1
        fill = PALE if final else "FFFFFF"
        cells = [([(wrap_text(name, widths[0], 10, 1) or [""])[0]], "l", fill)]
        cells[0] = ([(cells[0][0][0], 10, INK, final)], "l", fill)
        for position, value in enumerate(counts):
            warn = position in (1, 2) and value > 0
            cells.append(([(str(value), 10, RED if warn else INK, final or warn)], "ctr", fill))
        rows.append((21, cells))
    shapes.append(ppt_table(31, 24, 198, widths, rows))
    return ppt_page("이슈 현황 보고", f"기준일 {today}" + (f"  |  {note}" if note else ""), shapes)


def ppt_page(title, side, shapes):
    return {"title": title, "side": side, "shapes": shapes}


def list_slides(chosen, today):
    widths = [w for _, w, _ in LIST_COLUMNS]
    head = header_row([name for name, _, _ in LIST_COLUMNS])
    pages, rows, used = [], [head], head[0]
    for number, issue in enumerate(chosen, 1):
        row = list_row(number, issue, today)
        if len(rows) > 1 and used + row[0] > 424:
            pages.append(rows)
            rows, used = [head], head[0]
        rows.append(row)
        used += row[0]
    pages.append(rows)
    return [ppt_page("이슈 목록", f"기준일 {today}", [ppt_table(31, 20, 70, widths, rows)]) for rows in pages]


def slide_xml(page, number, total):
    shapes = [ppt_box(2, 0, 0, 960, 56, [(f"   {page['title']}", 22, "FFFFFF", True)], fill=NAVY, shine=True, shadow=True),
              ppt_box(5, 0, 56, 960, 3, [], fill=ORANGE),
              ppt_box(3, 440, 14, 504, 28, [(page["side"], 11, "DCE6F2", False)], align="r"),
              ppt_box(4, 860, 512, 84, 22, [(f"{number} / {total}", 10, GRAY, False)], align="r")]
    return (XML_HEAD + f'<p:sld {NS}><p:cSld><p:spTree>{EMPTY_TREE}{"".join(shapes + page["shapes"])}</p:spTree></p:cSld>'
            '<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>')


def theme_xml():
    colors = (("dk1", "000000"), ("lt1", "FFFFFF"), ("dk2", NAVY), ("lt2", PALE), ("accent1", NAVY), ("accent2", "C00000"),
              ("accent3", "C55A11"), ("accent4", "2E7D32"), ("accent5", "4472C4"), ("accent6", "7F7F7F"),
              ("hlink", "0563C1"), ("folHlink", "954F72"))
    scheme = "".join(f'<a:{name}><a:srgbClr val="{value}"/></a:{name}>' for name, value in colors)
    font = f'<a:latin typeface="{PPT_FONT}"/><a:ea typeface="{PPT_FONT}"/><a:cs typeface=""/>'
    fill = '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
    line = f'<a:ln w="9525">{fill}</a:ln>'
    effect = '<a:effectStyle><a:effectLst/></a:effectStyle>'
    return (XML_HEAD + '<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="dashboard">'
            f'<a:themeElements><a:clrScheme name="dashboard">{scheme}</a:clrScheme>'
            f'<a:fontScheme name="dashboard"><a:majorFont>{font}</a:majorFont><a:minorFont>{font}</a:minorFont></a:fontScheme>'
            f'<a:fmtScheme name="dashboard"><a:fillStyleLst>{fill * 3}</a:fillStyleLst><a:lnStyleLst>{line * 3}</a:lnStyleLst>'
            f'<a:effectStyleLst>{effect * 3}</a:effectStyleLst><a:bgFillStyleLst>{fill * 3}</a:bgFillStyleLst></a:fmtScheme>'
            '</a:themeElements></a:theme>')


def relations(*targets):
    body = "".join(f'<Relationship Id="rId{n}" Type="{REL}/{kind}" Target="{target}"/>'
                   for n, (kind, target) in enumerate(targets, 1))
    return XML_HEAD + f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{body}</Relationships>'


def make_pptx(pages):
    count = len(pages)
    types = [("/ppt/presentation.xml", "presentationml.presentation.main"),
             ("/ppt/slideMasters/slideMaster1.xml", "presentationml.slideMaster"),
             ("/ppt/slideLayouts/slideLayout1.xml", "presentationml.slideLayout"), ("/ppt/theme/theme1.xml", "theme"),
             *((f"/ppt/slides/slide{n}.xml", "presentationml.slide") for n in range(1, count + 1))]
    files = {
        "[Content_Types].xml": XML_HEAD + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            + "".join(f'<Override PartName="{name}" ContentType="{TYPE}{kind}+xml"/>' for name, kind in types) + "</Types>",
        "_rels/.rels": relations(("officeDocument", "ppt/presentation.xml")),
        "ppt/presentation.xml": XML_HEAD + f'<p:presentation {NS}><p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst>'
            "<p:sldIdLst>" + "".join(f'<p:sldId id="{255 + n}" r:id="rId{n + 2}"/>' for n in range(1, count + 1)) + "</p:sldIdLst>"
            f'<p:sldSz cx="{SLIDE_W}" cy="{SLIDE_H}"/><p:notesSz cx="6858000" cy="9144000"/></p:presentation>',
        "ppt/_rels/presentation.xml.rels": relations(
            ("slideMaster", "slideMasters/slideMaster1.xml"), ("theme", "theme/theme1.xml"),
            *(("slide", f"slides/slide{n}.xml") for n in range(1, count + 1))),
        "ppt/slideMasters/slideMaster1.xml": XML_HEAD + f'<p:sldMaster {NS}><p:cSld><p:spTree>{EMPTY_TREE}</p:spTree></p:cSld>'
            '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" '
            'accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
            '<p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst></p:sldMaster>',
        "ppt/slideMasters/_rels/slideMaster1.xml.rels": relations(
            ("slideLayout", "../slideLayouts/slideLayout1.xml"), ("theme", "../theme/theme1.xml")),
        "ppt/slideLayouts/slideLayout1.xml": XML_HEAD + f'<p:sldLayout {NS} type="blank"><p:cSld name="빈 화면"><p:spTree>{EMPTY_TREE}</p:spTree></p:cSld>'
            '<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>',
        "ppt/slideLayouts/_rels/slideLayout1.xml.rels": relations(("slideMaster", "../slideMasters/slideMaster1.xml")),
        "ppt/theme/theme1.xml": theme_xml(),
    }
    for number, page in enumerate(pages, 1):
        files[f"ppt/slides/slide{number}.xml"] = slide_xml(page, number, count)
        files[f"ppt/slides/_rels/slide{number}.xml.rels"] = relations(("slideLayout", "../slideLayouts/slideLayout1.xml"))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content.encode("utf-8"))
    return buffer.getvalue()


ISSUE_SHEET = (("번호", 10), ("발생일", 12), ("긴급도", 8), ("상태", 8), ("업체", 14), ("층", 7), ("위치", 16), ("이슈 내용", 40), ("상세 내용", 40),
               ("분류", 10), ("원인 주체", 12), ("조치 담당", 11), ("조치 기한", 12), ("지난 일수", 10), ("조치 내용", 34),
               ("완료일", 12), ("등록일", 12), ("증빙 파일", 34))


def issue_workbook(chosen, today):
    rows = []
    for issue in chosen:
        late = issue_late(issue, today)
        over = (date.fromisoformat(today) - date.fromisoformat(issue["due"])).days if late else ""
        status_style = 5 if issue["status"] == "done" else 3
        rows.append([(issue_label(issue), 3), (issue["occurred"], 4), (URGENCY_NAME[issue["urgency"]], 8 if issue["urgency"] == "high" else 3),
                     (STATUS_NAME[issue["status"]], status_style), (issue["vendor"], 2), (issue["floor"], 3),
                     (issue["location"], 9), (issue["title"], 9), (issue["detail"], 9), (issue["category"], 3),
                     (issue["cause"], 2), (issue["owner"], 3), (issue["due"], 6 if late else 4), (over, 3),
                     (issue["action"], 9), (issue["doneAt"], 5), (issue["created"][:10], 4),
                     ("\n".join(file_names(issue)), 9)])
    counts = [[(name, 2), *((value, 3) for value in values)] for name, values in vendor_rows(chosen, today, None)]
    summary = (("업체", 24), ("미해결", 10), ("긴급", 10), ("기한 지남", 12), ("조치중", 10), ("완료", 10), ("계", 10))
    return make_xlsx([("이슈 목록", ISSUE_SHEET, rows), ("업체별 현황", summary, counts)])


def report_rows(body, kind, empty):
    """화면에 보이는 자료를 보이는 순서대로, 보고서 형식과 함께."""
    form = body.get("form") or "pptx"
    if form not in ("pptx", "xlsx"):
        raise AppError("알 수 없는 보고서 형식이에요.")
    ids = body.get("ids")
    if not isinstance(ids, list) or not ids:
        raise AppError(empty)
    with LOCK, database() as db:
        found = [read_item(db, kind, str(i)) for i in ids[:3000]]
    chosen = [i for i in found if i and not i.get("deleted")]
    if not chosen:
        raise AppError(empty)
    return form, chosen


def report_file(title, form, data, slides, count):
    return {"name": f"{title}_{datetime.now():%Y%m%d_%H%M}.{form}", "slides": slides, "count": count,
            "data": base64.b64encode(data).decode("ascii")}


def issue_report(body):
    """화면에 보이는 이슈를 보이는 순서대로 PPT나 엑셀로."""
    form, chosen = report_rows(body, "issue", "보고서에 넣을 이슈가 없어요.")
    today = date.today().isoformat()
    if form == "xlsx":
        return report_file("이슈보고", form, issue_workbook(chosen, today), 2, len(chosen))
    pages = [summary_slide(chosen, today, clean_text(body.get("note"), 80))] + list_slides(chosen, today)
    return report_file("이슈보고", form, make_pptx(pages), len(pages), len(chosen))


# ---------------------------------------------------------------- 안전품질 조치 사실확인 보고서 (PPT·엑셀)
SAFETY_COLUMNS = (("번호", 52, "ctr"), ("날짜", 64, "ctr"), ("협력사", 84, "l"), ("조치 내용", 274, "l"), ("담당자", 66, "ctr"),
                  ("조치 근거", 150, "l"), ("담당팀 확인", 128, "l"), ("비고", 102, "l"))
SAFETY_COUNTS = ("전체", "확인 완료", "확인중", "이견 있음", "미요청", "근거 없음")


def safety_counts(items):
    return [len(items), *(sum(i["confirm"] == state for i in items) for state in ("agreed", "asked", "disputed", "none")),
            sum(i["hasBasis"] == "no" for i in items)]


def safety_rows(chosen, limit=11):
    """협력사별 건수와 합계."""
    groups = {}
    for item in chosen:
        groups.setdefault(item["vendor"] or "(협력사 미지정)", []).append(item)
    ordered = sorted(groups.items(), key=lambda g: (-len(g[1]), g[0]))
    return [(name, safety_counts(items)) for name, items in fold_groups(ordered, limit)] + [("합계", safety_counts(chosen))]


def safety_word(chosen):
    """보고서 이름: 담긴 구분이 하나면 그 이름, 섞여 있으면 안전품질."""
    groups = {i["group"] for i in chosen}
    return SAFETY_GROUP[groups.pop()] if len(groups) == 1 else "안전품질"


def safety_summary(chosen, today, note):
    values = safety_rows(chosen)
    shapes, number = [], 10
    colors = (NAVY, GREEN, ORANGE, RED, GRAY, RED)
    for index, (label, value, color) in enumerate(zip(SAFETY_COUNTS, values[-1][1], colors)):
        shapes.append(ppt_box(number, 24 + index * 153, 78, 147, 78,
                              [(label, 12, GRAY, False), (f"{value}건", 28, color, True)], fill="FFFFFF", align="ctr",
                              round_=9000, shadow=True, border="E1E7EE"))
        number += 1
    shapes.append(ppt_box(30, 24, 170, 400, 24, [("협력사별 현황", 13, NAVY, True)]))
    widths = [270, 107, 107, 107, 107, 107, 107]
    rows = [header_row(("협력사", *SAFETY_COUNTS))]
    for index, (name, counts) in enumerate(values):
        final = index == len(values) - 1
        fill = PALE if final else "FFFFFF"
        cells = [([((wrap_text(name, widths[0], 10, 1) or [""])[0], 10, INK, final)], "l", fill)]
        for position, value in enumerate(counts):
            warn = position in (3, 5) and value > 0
            cells.append(([(str(value), 10, RED if warn else INK, final or warn)], "ctr", fill))
        rows.append((21, cells))
    shapes.append(ppt_table(31, 24, 198, widths, rows))
    days = sorted(i["date"] for i in chosen)
    parts = [(word, sum(i["group"] == key for i in chosen)) for key, word in SAFETY_GROUP.items()]
    mixed = " · ".join(f"{word} {count}건" for word, count in parts) if all(count for _, count in parts) else ""
    side = "  |  ".join(v for v in (f"기준일 {today}", f"기록 기간 {days[0]} ~ {days[-1]}", mixed, note) if v)
    if len(side) > 90:
        side = side[:89] + "…"
    return ppt_page(f"{safety_word(chosen)}조치 사실확인 보고", side, shapes)


def safety_list_row(index, item):
    fill = "FFFFFF" if index % 2 else "F8FAFC"
    state = item["confirm"]
    state_color = {"none": GRAY, "asked": ORANGE, "agreed": GREEN, "disputed": RED}[state]
    answered = " ".join(v for v in (item["confirmedAt"], item["confirmer"]) if v)
    if state == "asked" and item["askedAt"]:
        answered = f"{item['askedAt']} 요청"
    cells, tallest = [], 14.0
    for name, width, align in SAFETY_COLUMNS:
        back = fill
        # (글, 크기, 색, 굵게, 최대 줄 수)
        if name == "번호":
            blocks = [(safety_label(item), 9, INK, False, 1)]
        elif name == "날짜":
            blocks = [(item["date"], 9, INK, False, 1)]
        elif name == "협력사":
            blocks = [(item["vendor"] or "-", 9, INK, False, 4)]
        elif name == "조치 내용":
            blocks = [(item["content"], 9, INK, False, 24), (evidence_line(item), 8, NAVY, False, 3)]
        elif name == "담당자":
            blocks = [(item["owner"] or "-", 9, INK, False, 3)]
        elif name == "조치 근거":
            missing = item["hasBasis"] == "no"
            blocks = [(SAFETY_BASIS[item["hasBasis"]], 9.5, RED if missing else INK, True, 1),
                      (item["basis"], 8.5, INK, False, 2), (item["basisDetail"], 8, GRAY, False, 14)]
        elif name == "담당팀 확인":
            blocks = [(SAFETY_STATE[state], 9.5, state_color, True, 1), (answered, 8, GRAY, False, 2),
                      (item["reply"], 8, INK, False, 18)]
            if state == "disputed":
                back = PINK
        else:
            blocks = [(item["note"] or "-", 8.5, INK, False, 14)]
        lines = [(line, s, c, b) for value, s, c, b, limit in blocks if value for line in wrap_text(value, width, s, limit)]
        tallest = max(tallest, sum(s * 1.25 for _, s, _, _ in lines))
        cells.append((lines, align, back))
    return tallest + 8, cells


def safety_slides(chosen, today):
    widths = [w for _, w, _ in SAFETY_COLUMNS]
    head = header_row([name for name, _, _ in SAFETY_COLUMNS])
    pages, rows, used = [], [head], head[0]
    for index, item in enumerate(chosen, 1):
        row = safety_list_row(index, item)
        if len(rows) > 1 and used + row[0] > 424:
            pages.append(rows)
            rows, used = [head], head[0]
        rows.append(row)
        used += row[0]
    pages.append(rows)
    title = f"{safety_word(chosen)}조치 사실확인 목록"
    return [ppt_page(title, f"기준일 {today}", [ppt_table(31, 20, 70, widths, rows)]) for rows in pages]


SAFETY_SHEET = (("구분", 7), ("번호", 9), ("날짜", 12), ("협력사", 14), ("조치 내용", 56), ("담당자", 12), ("조치 근거", 10),
                ("근거 종류", 22), ("근거 조항·내용", 36), ("담당팀 확인", 13), ("확인 요청일", 12), ("확인(회신)일", 13), ("확인자", 11),
                ("담당팀 의견", 40), ("비고", 28), ("증빙 파일", 34))


def safety_workbook(chosen):
    rows = []
    for item in chosen:
        look = {"agreed": 5, "disputed": 8}.get(item["confirm"], 3)
        rows.append([(SAFETY_GROUP[item["group"]], 3), (safety_label(item), 3), (item["date"], 4), (item["vendor"], 2),
                     (item["content"], 9), (item["owner"], 3),
                     (SAFETY_BASIS[item["hasBasis"]], 8 if item["hasBasis"] == "no" else 3), (item["basis"], 9),
                     (item["basisDetail"], 9), (SAFETY_STATE[item["confirm"]], look), (item["askedAt"], 4),
                     (item["confirmedAt"], 4), (item["confirmer"], 3), (item["reply"], 9), (item["note"], 9),
                     ("\n".join(file_names(item)), 9)])
    counts = [[(name, 2), *((value, 3) for value in values)] for name, values in safety_rows(chosen, None)]
    summary = (("협력사", 24), *((name, 12) for name in SAFETY_COUNTS))
    return make_xlsx([(f"{safety_word(chosen)}조치 확인", SAFETY_SHEET, rows), ("협력사별 현황", summary, counts)])


def safety_report(body):
    """화면에 보이는 안전품질 기록을 날짜·구분·번호 순서로 PPT나 엑셀로."""
    form, chosen = report_rows(body, "safety", "보고서에 넣을 기록이 없어요.")
    chosen.sort(key=lambda i: (i["date"], safety_order(i)))   # 보고서는 날짜가 빠른 것부터
    today = date.today().isoformat()
    if form == "xlsx":
        return report_file(f"{safety_word(chosen)}조치확인", form, safety_workbook(chosen), 2, len(chosen))
    pages = [safety_summary(chosen, today, clean_text(body.get("note"), 80))] + safety_slides(chosen, today)
    return report_file(f"{safety_word(chosen)}조치확인", form, make_pptx(pages), len(pages), len(chosen))


# ---------------------------------------------------------------- 장비 일정 보고서 (PPT·엑셀)
def stage_state(plan, actual, today):
    """(보여 줄 날짜, 설명, 상태)"""
    if plan == "-":
        return "-", "해당없음", "na"
    if actual:
        return actual, "완료", "done"
    if not plan:
        return "", "미정", "empty"
    if plan < today:
        return plan, f"{(date.fromisoformat(today) - date.fromisoformat(plan)).days}일 지연", "late"
    if plan == today:
        return plan, "오늘", "today"
    return plan, f"D-{(date.fromisoformat(plan) - date.fromisoformat(today)).days}", "plan"


def equip_flags(row, today):
    """아직 챙겨야 할 것: 지연, 입고 예정이 요청일보다 늦음, 요청일이 지났는데 입고일 미정."""
    flags = [f"{label} 지연" for stage, label in SCHED_STAGES
             if stage_state(row[stage]["plan"], row[stage]["actual"], today)[2] == "late"]
    arrive = arrival(row)
    if row["rq"] and not row["si"]["actual"]:
        if arrive and arrive > row["rq"]:
            flags.append(f"요청보다 {(date.fromisoformat(arrive) - date.fromisoformat(row['rq'])).days}일 늦음")
        elif not arrive and row["si"]["plan"] != "-" and row["rq"] < today:
            flags.append("요청일 지남·입고일 미정")
    return flags


def arrival(row):
    """들어올 것으로 보는 날: 업체 입고예정일과 입고검사 예정일 중 늦은 날. 둘 다 없으면 ""."""
    return max((d for d in (row.get("av", ""), row["si"]["plan"]) if d and d != "-"), default="")


def late_cell(row):
    """'요청보다 늦음' 을 표시할 칸."""
    return "av" if row.get("av") and row["av"] == arrival(row) else "si"


STATE_LOOK = {"done": (GREEN, "EAF5EB"), "late": (RED, PINK), "today": (ORANGE, "FDF0E3"),
              "plan": (INK, "FFFFFF"), "empty": (GRAY, "FFFFFF"), "na": (GRAY, "F2F2F2")}
SHEET_WIDTHS = {"gong": (55, 10), "name": (170, 30), "batch": (50, 8), "qty": (58, 8), "tags": (150, 24), "other": (60, 12), "vendor": (90, 16),
                "scope": (90, 18), "tc": (40, 8), "rq": (78, 13), "av": (86, 13), "fi": (86, 13), "si": (100, 15), "notes": (210, 48)}


def month_day(value):
    return value[5:].replace("-", "/") if len(value) == 10 else value


def equip_titles(group):
    """층/종류 칸의 이름은 묶는 기준의 반대편."""
    names = dict(SCHED_COLUMNS)
    names["other"] = "층" if group == "kind" else "종류"
    return names


def latest_note(row):
    if not row["notes"]:
        return ""
    note = row["notes"][0]
    return f"[{month_day(note['date'])}] {' '.join(note['text'].split())}"


def equip_slide_row(number, row, shown, group, today):
    fill = "FFFFFF" if number % 2 else "F8FAFC"
    other = row["floor"] if group == "kind" else row["kind"]
    cells, tallest = [], 12.0
    flags = equip_flags(row, today)
    for key, width in shown:
        if key in ("fi", "si"):
            day, words, state = stage_state(row[key]["plan"], row[key]["actual"], today)
            color, back = STATE_LOOK[state]
            if key == "si" and any("요청" in f for f in flags) and state != "late" and late_cell(row) == "si":
                words, color, back = next(f for f in flags if "요청" in f).replace("·입고일 미정", ""), RED, PINK
                state = "late"
            lines = [(month_day(day) or "미정", 9.5, color, state in ("late", "today"))]
            if words not in ("미정", "해당없음"):
                lines.append((words, 7.5, color, False))
            cells.append((lines, "ctr", back if state not in ("plan", "empty") else fill))
        elif key == "av" and late_cell(row) == "av" and any("요청보다" in f for f in flags):
            words = next(f for f in flags if "요청보다" in f)
            cells.append(([(month_day(row["av"]), 9.5, RED, True), (words, 7.5, RED, False)], "ctr", PINK))
        else:
            text = {"other": other, "rq": month_day(row["rq"]), "av": month_day(row["av"]), "notes": latest_note(row)}.get(key)
            if text is None:
                text = row[key]
            size = 9.5 if key == "name" else 8.5 if key == "notes" else 9
            lines = [(line, size, INK, key == "name") for line in wrap_text(text, width, size, 3 if key == "notes" else 2)]
            lines = lines or [("-", size, GRAY, False)]
            cells.append((lines, "ctr" if key in ("other", "rq", "av", "qty", "gong", "tc") else "l", fill))
        tallest = max(tallest, sum(s * 1.25 for _, s, _, _ in cells[-1][0]))
    return tallest + 7, cells


def grouped_equips(rows, group, meta):
    names = meta["kinds" if group == "kind" else "floors"]
    found = {}
    for row in rows:
        found.setdefault(row[group], []).append(row)
    rank = {name: n for n, name in enumerate(names)}
    return sorted(found.items(), key=lambda g: (g[0] == "", rank.get(g[0], len(rank)), g[0]))


def equip_summary(groups, group, rows, today, note):
    week = (date.fromisoformat(today) + timedelta(days=7)).isoformat()
    flags = [equip_flags(r, today) for r in rows]
    soon = sum(1 for r in rows for stage, _ in SCHED_STAGES
               if not r[stage]["actual"] and r[stage]["plan"] != "-" and today <= r[stage]["plan"] <= week)
    shapes = []
    for index, (label, value, color) in enumerate((
            ("장비", f"{len(rows)}건", NAVY), ("지연 장비", f"{sum(any('지연' in f for f in x) for x in flags)}건", RED),
            ("7일 이내 일정", f"{soon}건", ORANGE),
            ("입고요청 확인 필요", f"{sum(any('요청' in f for f in x) for x in flags)}건", RED))):
        shapes.append(ppt_box(10 + index, 24 + index * 230, 78, 222, 78,
                              [(label, 12, GRAY, False), (value, 28, color, True)], fill=PALE, align="ctr"))
    word = "종류" if group == "kind" else "층"
    shapes.append(ppt_box(20, 24, 170, 600, 24, [(f"{word}별 진행 (완료 / 대상)", 13, NAVY, True)]))
    ordered = [(name or "미지정", items) for name, items in groups]
    if len(ordered) > 11:
        ordered = ordered[:10] + [(f"그 외 {len(ordered) - 10}개", [r for _, items in ordered[10:] for r in items])]
    widths = [240, 90, 140, 160, 130, 152]
    table = [header_row((word, "장비", "공장검사", "입고일", "지연", "요청 확인"))]
    for index, (name, items) in enumerate([*ordered, ("합계", rows)]):
        final = index == len(ordered)
        values = [name, str(len(items))]
        for stage, _ in SCHED_STAGES:
            part = [r for r in items if r[stage]["plan"] != "-" and (r[stage]["plan"] or r[stage]["actual"])]
            values.append(f"{sum(bool(r[stage]['actual']) for r in part)} / {len(part)}")
        found = [equip_flags(r, today) for r in items]
        counts = [sum(any(word_ in f for f in x) for x in found) for word_ in ("지연", "요청")]
        values += [str(c) for c in counts]
        fill = PALE if final else "FFFFFF"
        table.append((21, [([(value, 10, RED if position >= 4 and value != "0" else INK,
                              final or (position >= 4 and value != "0"))], "l" if position == 0 else "ctr", fill)
                           for position, value in enumerate(values)]))
    shapes.append(ppt_table(31, 24, 198, widths, table))
    return ppt_page("장비 일정 현황", f"기준일 {today}" + (f"  |  {note}" if note else ""), shapes)


def equip_slides(groups, group, keys, today, slabs=None):
    """묶음 제목 줄을 넣어 한 장에 이어 담음. 묶음이 다음 장으로 넘어가면 제목을 다시 적음."""
    names = equip_titles(group)
    total = sum(SHEET_WIDTHS[k][0] for k in keys)
    shown = [(k, round(SHEET_WIDTHS[k][0] * 920 / total)) for k in keys]
    widths = [w for _, w in shown]
    head = header_row([names[k] for k in keys])
    word = "종류" if group == "kind" else "층"
    pages, rows, used = [], [head], head[0]
    for name, items in groups:
        # 층별 보고서는 층 제목 바로 아래에 슬라브 일정
        tops = [(18, [([(slab_text(line), 9.5, INK, True)], "l", "FDF0E3")])
                for line in slab_lines((slabs or {}).get(name), name, today)]
        lines = tops + [equip_slide_row(number, row, shown, group, today) for number, row in enumerate(items, 1)]
        for number, line in enumerate(lines, 1):
            title = f"{word}: {name or '미지정'} ({len(items)}건)" + (" · 계속" if number > 1 else "")
            label = (19, [([(title, 10, NAVY, True)], "l", PALE)])
            if len(rows) > 1 and used + line[0] + (label[0] if number == 1 else 0) > 424:
                pages.append(rows)
                rows, used = [head], head[0]
            if number == 1 or len(rows) == 1:
                rows.append(label)
                used += label[0]
            rows.append(line)
            used += line[0]
    pages.append(rows)
    return [ppt_page(f"{word}별 장비 일정", f"기준일 {today}", [ppt_table(31, 20, 70, widths, rows)]) for rows in pages]


def equip_workbook(groups, group, keys, today, slabs=None):
    styles = {"done": 5, "late": 6, "today": 7, "plan": 4, "empty": 4, "na": 3}
    names = equip_titles(group)
    first = "종류" if group == "kind" else "층"
    columns = [(first, 14)]
    for key in keys:
        if key in ("fi", "si"):
            columns += [(f"{names[key]} 예정", 18), (f"{names[key]} 완료", 18)]
        elif key == "notes":
            columns.append(("최근 비고", 48))
        else:
            columns.append((names[key], SHEET_WIDTHS[key][1]))
    columns.append(("확인 필요", 34))
    table, notes, plans = [], [], []
    for name, items in groups:
        for line in slab_lines((slabs or {}).get(name), name, today):
            cells = [("", 2)] * len(columns)
            cells[0], cells[1 + sum(2 if k in ("fi", "si") else 1 for k in keys[:keys.index("name")])] = (name, 2), (slab_text(line), 2)
            table.append(cells)
            plans.append([(name, 3), (line[0], 3), (line[1], 4), (line[2], 4), (line[3], 3)])
        for row in items:
            flags = equip_flags(row, today)
            line = [(name or "미지정", 2)]
            for key in keys:
                if key in ("fi", "si"):
                    state = stage_state(row[key]["plan"], row[key]["actual"], today)[2]
                    line += ([("해당없음", 3), ("", 4)] if state == "na" else
                             [(row[key]["plan"], 4 if state == "done" else styles[state]), (row[key]["actual"], 5)])
                elif key == "rq":
                    line.append((row["rq"], 4))
                elif key == "av":
                    late = late_cell(row) == "av" and any("요청보다" in f for f in flags)
                    line.append((row["av"], 6 if late else 4))
                elif key in ("qty", "tc"):
                    line.append((row[key], 3))
                elif key == "other":
                    line.append((row["floor" if group == "kind" else "kind"], 3))
                elif key == "notes":
                    line.append((latest_note(row), 2))
                else:
                    line.append((row[key], 2))
            line.append((", ".join(flags), 8 if flags else 2))
            table.append(line)
            for note in row["notes"]:
                notes.append([(row["kind"], 2), (row["floor"], 3), (row["name"], 2), (note["date"], 4),
                              (" / ".join(l.strip() for l in note["text"].split("\n") if l.strip()), 2)])
    sheets = [("장비 일정", columns, table)]
    if plans:
        sheets.append(("슬라브 일정", [("층", 10), ("구분", 12), ("시작", 13), ("마지막", 13), ("상태", 22)], plans))
    if notes:
        sheets.append(("비고 기록", [("종류", 14), ("층", 8), ("기자재명", 30), ("날짜", 13), ("내용", 90)], notes))
    return make_xlsx(sheets)


def equip_report(body):
    """화면에 보이는 장비·열을 보이는 묶음대로 PPT 또는 엑셀로."""
    ids, form = body.get("ids"), body.get("format")
    group = "floor" if body.get("group") == "floor" else "kind"
    if form not in ("pptx", "xlsx"):
        raise AppError("알 수 없는 보고서 형식이에요.")
    if not isinstance(ids, list) or not ids:
        raise AppError("보고서에 넣을 장비가 없어요.")
    with LOCK, database() as db:
        found = [read_item(db, "equip", str(i)) for i in ids[:3000]]
        meta = sched_meta(db)
        slabs = {s["id"]: s for s in all_items(db, "slab")}
    rows = [r for r in found if r and not r.get("deleted")]
    if not rows:
        raise AppError("보고서에 넣을 장비가 없어요.")
    keys = [k for k, _ in SCHED_COLUMNS if k == "name" or k not in meta["hidden"]]
    today = date.today().isoformat()
    groups = grouped_equips(rows, group, meta)
    if group == "floor":   # 장비가 없어도 일정을 적은 층은 화면처럼 함께 넣음
        shown = body.get("floors") if isinstance(body.get("floors"), list) else []
        known = {name for name, _ in groups}
        extra = [f for f in meta["floors"] if f in shown and f not in known and slab_lines(slabs.get(f), f, today)]
        rank = {name: n for n, name in enumerate(meta["floors"])}
        groups = sorted([*groups, *((f, []) for f in extra)], key=lambda g: (g[0] == "", rank.get(g[0], len(rank)), g[0]))
    else:
        slabs = {}
    if form == "pptx":
        pages = [equip_summary([g for g in groups if g[1]], group, rows, today, clean_text(body.get("note"), 80))]
        pages += equip_slides(groups, group, keys, today, slabs)
        data, size = make_pptx(pages), len(pages)
    else:
        data, size = equip_workbook(groups, group, keys, today, slabs), 1
    return {"name": f"장비일정_{datetime.now():%Y%m%d_%H%M}.{form}", "pages": size, "count": len(rows),
            "data": base64.b64encode(data).decode("ascii")}


# ---- 엑셀(.xlsx)
# 서식 번호: 1 머리글 / 2 글자 / 3 가운데 / 4 날짜 / 5 완료 날짜 / 6 지연 날짜 / 7 오늘 날짜 / 8 지연 글자 / 9 긴 글(줄 바꿈)
#           10 금액 / 11 공수 / 12 합계 글자 / 13 합계 금액
def excel_styles():
    border = "".join(f'<{side} style="thin"><color rgb="FF{LINE}"/></{side}>' for side in ("left", "right", "top", "bottom"))

    def font(color, bold=False):
        return f'<font>{"<b/>" if bold else ""}<sz val="10"/><color rgb="FF{color}"/><name val="{PPT_FONT}"/><family val="3"/></font>'

    fonts = [font(INK), font("FFFFFF", True), font(GREEN), font(RED, True), font(ORANGE, True), font(INK, True)]
    solid = lambda color: f'<fill><patternFill patternType="solid"><fgColor rgb="FF{color}"/><bgColor indexed="64"/></patternFill></fill>'
    fills = ['<fill><patternFill patternType="none"/></fill>', '<fill><patternFill patternType="gray125"/></fill>',
             solid(NAVY), solid(PINK), solid("FDF0E3")]

    def xf(font_id, fill_id=0, number=0, align="left", wrap=False):
        folded = ' wrapText="1"' if wrap else ""
        return (f'<xf numFmtId="{number}" fontId="{font_id}" fillId="{fill_id}" borderId="1" xfId="0" applyNumberFormat="1" '
                f'applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">'
                f'<alignment horizontal="{align}" vertical="center"{folded}/></xf>')

    styles = ['<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>', xf(1, 2, 0, "center"), xf(0), xf(0, 0, 0, "center"),
              xf(0, 0, 164, "center"), xf(2, 0, 164, "center"), xf(3, 3, 164, "center"), xf(4, 4, 164, "center"), xf(3, 3), xf(0, wrap=True),
              xf(0, 0, 3, "right"), xf(0, 0, 165, "center"), xf(5), xf(5, 0, 3, "right")]
    return (XML_HEAD + '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<numFmts count="2"><numFmt numFmtId="164" formatCode="yyyy\\-mm\\-dd"/><numFmt numFmtId="165" formatCode="0.000"/></numFmts>'
            f'<fonts count="{len(fonts)}">{"".join(fonts)}</fonts><fills count="{len(fills)}">{"".join(fills)}</fills>'
            f'<borders count="2"><border><left/><right/><top/><bottom/><diagonal/></border><border>{border}<diagonal/></border></borders>'
            '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
            f'<cellXfs count="{len(styles)}">{"".join(styles)}</cellXfs>'
            '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>')


def column_letter(index):
    letters = ""
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        letters = chr(65 + rest) + letters
    return letters


def excel_cell(reference, value, style):
    if isinstance(value, (int, float)):
        return f'<c r="{reference}" s="{style}"><v>{value}</v></c>'
    if value == "" or value is None:
        return f'<c r="{reference}" s="{style}"/>'
    if style in (4, 5, 6, 7) and real_date(value):
        serial = (date.fromisoformat(value) - date(1899, 12, 30)).days
        return f'<c r="{reference}" s="{style}"><v>{serial}</v></c>'
    # 글자는 수식으로 실행되지 않는 문자열 칸에 넣음
    return f'<c r="{reference}" s="{style}" t="inlineStr"><is><t xml:space="preserve">{xml_text(value)}</t></is></c>'


def row_height(columns, row):
    """긴 글 칸이 모두 보이는 줄 높이. 한 줄이면 기본 높이."""
    lines = max((sum(max(1, len(wrap_text(part, width * 5.25 + 9, 10, 60))) for part in str(value).split("\n"))
                 for (_, width), (value, style) in zip(columns, row) if style == 9 and value), default=1)
    return f' ht="{min(409, lines * 13.5 + 4)}" customHeight="1"' if lines > 1 else ""


def excel_sheet(columns, rows):
    """columns: [(제목, 너비)], rows: [[(값, 서식)]]"""
    cols = "".join(f'<col min="{n}" max="{n}" width="{width}" customWidth="1"/>' for n, (_, width) in enumerate(columns, 1))
    table = [[(name, 1) for name, _ in columns], *rows]
    body = "".join(f'<row r="{r}"{row_height(columns, row)}>' + "".join(excel_cell(f"{column_letter(c)}{r}", value, style)
                                                                      for c, (value, style) in enumerate(row)) + "</row>"
                   for r, row in enumerate(table, 1))
    area = f"A1:{column_letter(len(columns) - 1)}{len(table)}"
    return (XML_HEAD + '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f'<sheetPr><pageSetUpPr fitToPage="1"/></sheetPr><dimension ref="{area}"/><sheetViews><sheetView workbookViewId="0">'
            '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
            f'<sheetFormatPr defaultRowHeight="16.5"/><cols>{cols}</cols><sheetData>{body}</sheetData>'
            f'<autoFilter ref="{area}"/>'
            '<pageMargins left="0.4" right="0.4" top="0.5" bottom="0.5" header="0.3" footer="0.3"/>'
            '<pageSetup paperSize="9" orientation="landscape" fitToWidth="1" fitToHeight="0"/></worksheet>')


def make_xlsx(sheets):
    """sheets: [(시트 이름, 칸, 줄)]"""
    kind = "application/vnd.openxmlformats-officedocument.spreadsheetml."
    package = "http://schemas.openxmlformats.org/package/2006/"
    numbers = range(1, len(sheets) + 1)
    files = {
        "[Content_Types].xml": XML_HEAD + f'<Types xmlns="{package}content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            f'<Override PartName="/xl/workbook.xml" ContentType="{kind}sheet.main+xml"/>'
            f'<Override PartName="/xl/styles.xml" ContentType="{kind}styles+xml"/>'
            + "".join(f'<Override PartName="/xl/worksheets/sheet{n}.xml" ContentType="{kind}worksheet+xml"/>' for n in numbers)
            + "</Types>",
        "_rels/.rels": relations(("officeDocument", "xl/workbook.xml")),
        "xl/workbook.xml": XML_HEAD + f'<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="{REL}"><sheets>'
            + "".join(f'<sheet name="{xml_text(name)}" sheetId="{n}" r:id="rId{n}"/>' for n, (name, _, _) in zip(numbers, sheets))
            + "</sheets><definedNames>"
            + "".join(f'<definedName name="_xlnm._FilterDatabase" localSheetId="{n - 1}" hidden="1">'
                      f"'{xml_text(name)}'!$A$1:${column_letter(len(columns) - 1)}${len(rows) + 1}</definedName>"
                      for n, (name, columns, rows) in zip(numbers, sheets))
            + "</definedNames></workbook>",
        "xl/_rels/workbook.xml.rels": relations(*(("worksheet", f"worksheets/sheet{n}.xml") for n in numbers), ("styles", "styles.xml")),
        "xl/styles.xml": excel_styles(),
    }
    for n, (_, columns, rows) in zip(numbers, sheets):
        files[f"xl/worksheets/sheet{n}.xml"] = excel_sheet(columns, rows)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content.encode("utf-8"))
    return buffer.getvalue()


# ---------------------------------------------------------------- LOSS 통합 보고서 (내부용 엑셀)
# 이슈(발생일)와 안전품질(날짜)에서 LOSS 가 있는 기록만 한 파일에 모읍니다. 계산은 화면과 같습니다.
LOSS_KINDS = ("안전", "품질", "이슈")


def loss_hours(row):
    return row["day"] + row["over"] * row["overx"] + row["night"] * row["nightx"]


def loss_amount(row):
    if "amount" in row:   # 직접 입력
        return row["amount"]
    return int(row["people"] * loss_hours(row) * row["rate"] / 8 + 0.5)


def loss_days(row):
    return 0 if "amount" in row else row["people"] * loss_hours(row) / 8


def loss_records(db):
    live = lambda kind: [i for i in all_items(db, kind) if i["loss"] and not i.get("deleted")]
    records = [{"date": i["date"], "kind": SAFETY_GROUP[i["group"]], "no": i["no"], "label": safety_label(i), "vendor": i["vendor"],
                "place": "", "content": i["content"], "owner": i["owner"], "state": SAFETY_STATE[i["confirm"]], "loss": i["loss"]}
               for i in live("safety")]
    records += [{"date": i["occurred"], "kind": "이슈", "no": i["no"], "label": issue_label(i), "vendor": i["vendor"],
                 "place": " ".join(v for v in (i["floor"], i["location"]) if v), "content": i["title"], "owner": i["owner"],
                 "state": STATUS_NAME[i["status"]], "loss": i["loss"]} for i in live("issue")]
    return records


def loss_summary(chosen, key, order):
    """업체별·월별: 구분마다의 금액, 합계, 건수, 공수. 마지막 줄은 전체 합계."""
    groups = {}
    for record in chosen:
        groups.setdefault(key(record), []).append(record)

    def line(name, items, total=False):
        money = lambda found: (sum(loss_amount(r) for i in found for r in i["loss"]), 13 if total else 10)
        return [(name, 12 if total else 2), *(money([i for i in items if i["kind"] == kind]) for kind in LOSS_KINDS), money(items),
                (len(items), 3), (round(sum(loss_days(r) for i in items for r in i["loss"]), 3), 11)]

    return [line(name, items) for name, items in sorted(groups.items(), key=order)] + [line("합계", chosen, True)]


def loss_report(body):
    kinds = body.get("kinds")
    if not isinstance(kinds, list) or not kinds or any(k not in LOSS_KINDS for k in kinds):
        raise AppError("보고서에 넣을 구분을 골라 주세요.")
    start, end = clean_date(body.get("from")), clean_date(body.get("to"))
    if start and end and start > end:
        raise AppError("시작일이 끝일보다 뒤예요.")
    vendor = clean_text(body.get("vendor"), 80)
    with LOCK, database() as db:
        records = loss_records(db)
    chosen = sorted((r for r in records if r["kind"] in kinds and (not start or r["date"] >= start) and (not end or r["date"] <= end)
                     and (not vendor or clean_text(r["vendor"], 80) == vendor)),
                    key=lambda r: (r["date"], LOSS_KINDS.index(r["kind"]), r["no"]))
    if not chosen:
        raise AppError("고른 조건에 LOSS가 있는 기록이 없어요.")

    listing, detail = [], []
    for record in chosen:
        head = [(record["date"], 4), (record["kind"], 3), (record["label"], 3), (record["vendor"], 2)]
        crew = [r for r in record["loss"] if "amount" not in r]
        listing.append([*head, (record["place"], 9), (record["content"], 9), (record["owner"], 3), (record["state"], 3),
                        (sum(r["people"] for r in crew) if crew else "", 3),
                        (round(sum(loss_days(r) for r in crew), 3) if crew else "", 11),
                        (sum(loss_amount(r) for r in record["loss"]), 10)])
        for row in record["loss"]:
            if "amount" in row:
                cells = [("직접 입력", 3), *[("", 3)] * 7, ("", 11), (row["amount"], 10), (row["memo"], 9)]
            else:
                cells = [(row["role"] or "전체 평균", 3), (row["people"], 3), (row["day"], 3), (row["over"], 3), (row["overx"], 3),
                         (row["night"], 3), (row["nightx"], 3), (row["rate"], 10), (round(loss_days(row), 3), 11),
                         (loss_amount(row), 10), ("", 9)]
            detail.append([*head, *cells])
    totals = (*((f"{kind}(원)", 14) for kind in LOSS_KINDS), ("합계(원)", 15), ("건수", 8), ("공수", 10))
    columns = (("날짜", 12), ("구분", 7), ("번호", 10), ("업체", 16))
    sheets = [
        ("업체별 요약", (("업체", 24), *totals),
         loss_summary(chosen, lambda r: r["vendor"] or "(업체 미지정)",
                      lambda g: (-sum(loss_amount(r) for i in g[1] for r in i["loss"]), g[0]))),
        ("월별 요약", (("월", 14), *totals), loss_summary(chosen, lambda r: r["date"][:7], lambda g: g[0])),
        ("목록", (*columns, ("위치", 14), ("내용", 50), ("담당", 11), ("상태", 11), ("인원", 8), ("공수", 10), ("금액(원)", 15)), listing),
        ("산출 내역", (*columns, ("직종", 14), ("인원", 7), ("주간(h)", 9), ("연장(h)", 9), ("연장 배수", 10), ("야간(h)", 9),
                    ("야간 배수", 10), ("1공수 단가", 13), ("공수", 9), ("금액(원)", 14), ("직접 입력 내용", 44)), detail),
    ]
    return report_file("LOSS통합보고서", "xlsx", make_xlsx(sheets), len(sheets), len(chosen))


# ---------------------------------------------------------------- 회의록
NOTE_TYPES = {"weekly": "주간", "topic": "안건", "memo": "메모"}
NOTE_TEXTS = ("decided", "shared", "requests", "ongoing", "concerns", "history", "body")
NOTE_LISTS = ("open", "actions")
NOTE_META = ("date", "attendees", "category", "status")
NOTE_KEYS = ("type", "title", *NOTE_META, *NOTE_TEXTS, *NOTE_LISTS)
NOTE_LABELS = {"decided": "결정", "shared": "공유·전달", "requests": "요청·협조", "ongoing": "협의·검토 중", "open": "미결",
               "concerns": "우려", "actions": "액션", "history": "변경 이력", "body": "메모"}
NOTE_FOLDED = ("decided", "shared", "requests", "ongoing", "open", "concerns")   # 회의 내용에 합치는 예전 칸
NOTE_BODY_LIMIT = 30000
NOTE_ALIASES = {
    "decided": "결정 결정사항", "shared": "공유 공유전달 전달 전달사항 공유사항", "requests": "요청 요청협조 협조 협조요청 요청사항",
    "ongoing": "협의검토중 협의검토 협의 검토 검토중 논의", "open": "미결 미결사항", "concerns": "우려 우려사항 리스크",
    "actions": "액션 액션아이템 할일 action actions actionitems", "history": "변경이력 이력", "body": "회의내용 메모 본문 기타 내용"}
NOTE_HEADS = {word: key for key, words in NOTE_ALIASES.items() for word in words.split()}
NOTE_META_NAMES = {"날짜": "date", "일시": "date", "회의일": "date", "참석": "attendees", "참석자": "attendees",
                   "분류": "category", "상태": "status"}


def loose_date(text, base=""):
    """'12/1', '12월 1일', '2026.12.01' 같은 날짜. 연도가 없으면 회의 날짜에 맞춤. 못 읽으면 ""."""
    text = str(text or "").strip()
    start = date.fromisoformat(base) if real_date(base) else date.today()
    match = re.match(r"^(\d{4})\s*[-./년]\s*(\d{1,2})\s*[-./월]\s*(\d{1,2})", text)
    try:
        if match:
            return date(*map(int, match.groups())).isoformat()
        match = re.match(r"^(\d{1,2})\s*[-./월]\s*(\d{1,2})\s*일?\.?\s*(?:\(.\))?$", text)
        if not match:
            return ""
        month, day = map(int, match.groups())
        year = start.year + (1 if month < start.month - 6 else -1 if month > start.month + 6 else 0)
        return date(year, month, day).isoformat()
    except ValueError:
        return ""


def note_heading(line):
    """(제목 표시가 있는 줄인지, 알아본 칸 이름)"""
    text = line.strip()
    marked = re.match(r"^(?:#{1,6}\s*|[■▶]\s*)(.+)$", text) or re.match(r"^\[([^\]]+)\]$", text) \
        or re.match(r"^\*\*(.+?)\*\*\s*[:：]?$", text) or re.match(r"^([^-*•|]{1,14})[:：]$", text)
    if not marked:
        return False, None
    word = re.sub(r"[^0-9A-Za-z가-힣]", "", marked.group(1)).lower()
    return text.startswith(("#", "■", "▶")), NOTE_HEADS.get(word)


# 액션·미결 줄의 "내용 | 담당 | 기한" 을 나누는 기호: | 또는 ₩(태블릿에서 치기 쉬움).
# ₩ 는 줄 맨 앞, 괄호·쉼표 앞, 금액(₩50,000 · ₩1.5억 · 5,000₩)에서는 글자로 둡니다. ₩12/5 같은 기한 앞에서는 나눕니다.
ITEM_SPLIT = re.compile(r"\s*\|\s*|(?<!^)\s*[₩￦](?<!\d{3}[₩￦])(?![)\]}.,/])"
                        r"(?!(?!\d{1,2}[./-]\d{1,2}(?![\d억만천원,])|\d{4}[-./년]|\d{1,2}월)\d)\s*")


def plain_part(text):
    """내용·담당 칸에 남은 나눔 기호는 다시 읽을 때 갈라지지 않게 바꿔 둠."""
    return ITEM_SPLIT.sub(lambda m: m.group(0).replace("|", "/").replace("₩", "원").replace("￦", "원"), text)


def parse_item(line, base):
    text = re.sub(r"^\s*(?:[-*•▪]|\d{1,2}[.)])\s+", "", line).strip()
    box = re.match(r"^\[([ xXvV✔]?)\]\s*", text)
    done = bool(box and box.group(1).strip())
    if box:
        text = text[box.end():]
    if text.startswith("(완료) "):
        done, text = True, text[5:]
    sent = re.match(r"^(.*?)(?:\s+/ 담당 (.*?))?(?:\s+/ 기한 (.*))?$", text)
    if sent and (sent.group(2) or sent.group(3)):
        text = " | ".join([sent.group(1), sent.group(2) or "", sent.group(3) or ""])
    parts = [p.strip() for p in ITEM_SPLIT.split(text)]
    text, owner, due = parts[0], parts[1] if len(parts) > 1 else "", " ".join(parts[2:]).strip()
    day = loose_date(due, base)
    if due and not day:   # 날짜로 읽을 수 없는 기한은 내용에 남김
        text = f"{text} ({due})"
    return {"text": clean_text(text, 300), "owner": clean_text(owner, 60), "due": day, "done": done}


def trim_block(lines, limit=8000):
    return "\n".join(line.rstrip() for line in lines).strip("\n")[:limit]


def fold_note(note):
    """결정·공유·요청·미결처럼 나눠 적던 칸을 회의 내용(body) 한 칸으로. 미결은 체크박스 줄이 됩니다."""
    parts = []
    for key in NOTE_FOLDED:
        if key == "open":
            rows = []
            for item in note.get("open") or []:
                about = " · ".join(v for v in (item.get("owner"), item.get("due")) if v)
                rows.append(f"[{'x' if item.get('done') else ' '}] {item['text']}" + (f" ({about})" if about else ""))
            value = "\n".join(rows)
        else:
            value = note.get(key) or ""
        if value:
            parts.append(f"【{NOTE_LABELS[key]}】\n{value}")
    if not parts:
        return note
    if note.get("body"):
        # 이미 합친 글 앞에 다시 붙는 경우에는 제목을 겹쳐 달지 않음
        parts.append(note["body"] if note["body"].startswith("【") else f"【메모】\n{note['body']}")
    return {**note, **{key: "" for key in NOTE_FOLDED if key != "open"}, "open": [],
            "body": trim_block("\n\n".join(parts).split("\n"), NOTE_BODY_LIMIT)}


def fold_notes(db):
    """저장된 회의록을 한 칸 양식으로(한 번만). 되돌리기 목록도 함께 바꿉니다."""
    done = []
    for item_id, text in db.execute("SELECT id, data FROM item WHERE kind='note_'").fetchall():
        old = json.loads(text)
        new = fold_note(old)
        if new != old:
            write_item(db, "note_", item_id, new)
            done.append(["note_", item_id, old, new])
    # 맞춘 기록을 같이 바꾸지 않으면, 태블릿에서 고친 내용을 대시보드의 변경으로 덮게 됨
    for item_id, text in db.execute("SELECT id, data FROM item WHERE kind='notelink'").fetchall():
        link = json.loads(text)
        if link.get("rep") and fold_note(link["rep"]) != link["rep"]:
            write_item(db, "notelink", item_id, {**link, "rep": fold_note(link["rep"])})
    for number, text in db.execute("SELECT n, changes FROM history").fetchall():
        old = json.loads(text)
        new = [[kind, item_id, fold_note(before) if before else before, fold_note(after) if after else after]
               if kind == "note_" else [kind, item_id, before, after] for kind, item_id, before, after in old]
        if new != old:
            db.execute("UPDATE history SET changes=? WHERE n=?", (dumps(new), number))
    if done:
        db.execute("INSERT INTO log(at,label,changes) VALUES(?,?,?)", (now_text(), "회의록 내용 한 칸으로", dumps(done)))


def parse_note(title, content):
    title = clean_text(title) or "(제목 없음)"
    match = re.match(r"^\[(주간|주간회의|회의|안건|메모)\]\s*", title)
    kind = None
    if match:
        kind = {"안건": "topic", "메모": "memo"}.get(match.group(1), "weekly")
        title = title[match.end():] or "(제목 없음)"
    meta = {key: "" for key in NOTE_META}
    blocks = {key: [] for key in (*NOTE_TEXTS, *NOTE_LISTS)}
    current, headed = None, False
    for line in str(content or "").replace("\r", "").split("\n"):
        hashed, found = note_heading(line)
        if found:
            current, headed = found, True
            continue
        if hashed:   # 모르는 제목은 메모에 그대로
            current = "body"
        if current is None:
            pair = re.match(r"^\s*(%s)\s*[:：](.*)$" % "|".join(NOTE_META_NAMES), line)
            if pair:
                key, value = NOTE_META_NAMES[pair.group(1)], clean_text(pair.group(2), 300)
                meta[key] = loose_date(value) or value if key == "date" else value
                continue
        blocks[current or "body"].append(line)
    if meta["date"] and not real_date(meta["date"]):
        blocks["body"].insert(0, f"날짜: {meta['date']}")
        meta["date"] = ""
    if kind is None:
        kind = "weekly" if headed else "memo"
    lists = {key: [item for item in (parse_item(l, meta["date"]) for l in blocks[key] if l.strip())
                   if any(c.isalnum() for c in item["text"])]
             for key in NOTE_LISTS}
    return fold_note({"type": kind, "title": title, **meta,
                      **{key: trim_block(blocks[key], NOTE_BODY_LIMIT if key == "body" else 8000) for key in NOTE_TEXTS}, **lists})


def clean_section(key, value):
    """화면에서 쓴 내용 중 제목 줄처럼 보이는 것은 앞에 점을 붙여 다시 읽을 때 섞이지 않게 함."""
    lines = []
    for line in str(value or "").replace("\r", "").split("\n"):
        hashed, found = note_heading(line)
        lines.append("· " + line.strip() if found or (hashed and key != "body") else line)
    return trim_block(lines, NOTE_BODY_LIMIT if key == "body" else 8000)


def note_rep(note):
    return {**{key: note.get(key, "") for key in NOTE_KEYS if key not in NOTE_LISTS},
            **{key: [{k: item[k] for k in ("text", "owner", "due", "done")} for item in note.get(key, [])]
               for key in NOTE_LISTS}}


def keep_ids(old, fresh):
    """다시 읽은 항목에 예전 번호를 이어 줌: 같은 내용, 그다음 같은 순서."""
    free = list(old)
    result = [None] * len(fresh)
    for n, item in enumerate(fresh):
        hit = next((o for o in free if o["text"] == item["text"]), None)
        if hit:
            free.remove(hit)
            result[n] = {**item, "id": hit["id"]}
    for n, item in enumerate(fresh):
        if result[n] is None:
            hit = old[n] if n < len(old) and old[n] in free and len(old) == len(fresh) else None
            if hit:
                free.remove(hit)
            result[n] = {**item, "id": hit["id"] if hit else secrets.token_hex(4)}
    return result


def with_note(note, rep, day=""):
    fresh = {**note, **{key: rep[key] for key in NOTE_KEYS if key not in NOTE_LISTS},
             **{key: keep_ids(note.get(key, []), rep[key]) for key in NOTE_LISTS}}
    # 기한 없이 새로 적은 액션은 회의 날짜를 기한으로. 날짜가 없는 기록은 만든 날.
    # 원래 있던 액션은 건드리지 않아, 일부러 지운 기한이 다시 생기지 않습니다.
    known = {item["id"] for item in note.get("actions", [])}
    for item in fresh["actions"]:
        if item["id"] not in known and not item["due"] and not item["done"]:
            item["due"] = fresh["date"] or day or fresh.get("received") or date.today().isoformat()
    return fresh


# ---- 화면에서 하는 수정
def new_note(db):
    return {"id": secrets.token_hex(6), "created": now_text(), "deleted": "", "remoteGone": False, "push": True,
            "type": "weekly", "title": "", **{key: "" for key in (*NOTE_META, *NOTE_TEXTS)}, "open": [], "actions": []}


def live_note(db, item_id):
    item = read_item(db, "note_", str(item_id or ""))
    if item is None or item.get("deleted"):
        raise AppError("삭제됐거나 없는 기록이에요.")
    return item


def save_note(body):
    item_id = str(body.get("id") or "")

    def edit(db, put):
        old = live_note(db, item_id) if item_id else new_note(db)
        rep = note_rep(old)
        if "type" in body:
            if body["type"] not in NOTE_TYPES:
                raise AppError("알 수 없는 종류예요.")
            rep["type"] = body["type"]
        if "title" in body or not item_id:
            rep["title"] = clean_text(body.get("title"), 180)
        if not rep["title"]:
            raise AppError("제목을 입력해 주세요.")
        if "date" in body:
            rep["date"] = clean_date(body["date"])
        for key in ("attendees", "category", "status"):
            if key in body:
                rep[key] = clean_text(body[key], 300)
        for key in NOTE_TEXTS:
            if key in body:
                rep[key] = clean_section(key, body[key])
        for key in NOTE_LISTS:
            if key in body:
                lines = str(body[key] or "").replace("\r", "").split("\n")
                rep[key] = [i for i in (parse_item(l, rep["date"]) for l in lines if l.strip()) if i["text"]]
        note = with_note(old, rep)
        if "push" in body:
            note["push"] = bool(body["push"])
        put("note_", note["id"], note)
        return {"id": note["id"]}

    return change("회의록 수정" if item_id else "회의록 추가", edit)


def paste_note(body):
    """정리한 글이나 메모를 붙여넣어 한 건으로."""
    lines = str(body.get("text") or "").replace("\r", "").strip().split("\n")
    if not lines or not lines[0].strip():
        raise AppError("붙여넣을 내용이 없어요.")
    first = re.sub(r"^\s*(?:#{1,6}\s*|제목\s*[:：]\s*)", "", lines[0]).strip()
    if note_heading(lines[0])[1] or re.match(r"^\s*(%s)\s*[:：]" % "|".join(NOTE_META_NAMES), lines[0]):
        first, rest = "", lines
    else:
        rest = lines[1:]
    rep = parse_note(first or f"{date.today():%m/%d} 회의", "\n".join(rest))
    rep["date"] = rep["date"] or date.today().isoformat()

    mode = body.get("mode")
    with LOCK, database() as db:
        same = [n for n in all_items(db, "note_") if (n.get("title"), n.get("date")) == (rep["title"], rep["date"])]
    if same and mode not in ("replace", "new"):
        return {"same": same[0]["id"]}

    def edit(db, put):
        note = with_note(same[0] if same and mode == "replace" else new_note(db), rep)
        put("note_", note["id"], note)
        return {"id": note["id"], "type": note["type"]}

    return change("회의록 붙여넣기", edit)


# ---- 이어지는 회의: series = 묶음 번호(첫 회의), next = 이어 만든 다음 회의
def next_note(body):
    """제목·분류(프로젝트)·안 끝난 액션을 가져와 다음 회의를 만듦."""
    def edit(db, put):
        source = live_note(db, body.get("id"))
        after = read_item(db, "note_", source.get("next") or "")
        if after is not None and not after.get("deleted"):
            return {"id": after["id"], "made": False}
        series = source.get("series") or source["id"]
        note = new_note(db)
        note.update({"type": source["type"], "title": source["title"],
                     "category": source["category"], "date": date.today().isoformat(), "series": series,
                     "actions": [dict(a) for a in source.get("actions") or [] if not a.get("done")],
                     "push": source.get("push") is not False})
        put("note_", note["id"], note)
        # 안 끝난 액션은 새 회의로 넘어갔으므로, 지난 회의 것은 업무 탭에 다시 보이지 않게
        put("note_", source["id"], {**source, "series": series, "next": note["id"], "push": False,
                                    "pushBefore": source.get("push") is not False})
        return {"id": note["id"], "made": True}

    return change("다음 회의 만들기", edit)


def note_series(body):
    """따로 만든 회의를 묶음에 넣거나(to) 뺌(to 없음)."""
    def edit(db, put):
        note = live_note(db, body.get("id"))
        if not body.get("to"):
            put("note_", note["id"], {**note, "series": ""})
            return
        target = live_note(db, body.get("to"))
        series = target.get("series") or target["id"]
        old = note.get("series")
        moving = [n for n in all_items(db, "note_") if not n.get("deleted") and
                  (n["id"] == note["id"] or (old and n.get("series") == old))]
        put("note_", target["id"], {**target, "series": series})
        for n in moving:
            put("note_", n["id"], {**n, "series": series})

    change("회의 묶음 바꾸기", edit)
    return {}


def delete_note(body):
    def edit(db, put):
        note = live_note(db, body.get("id"))
        put("note_", note["id"], {**note, "deleted": now_text()})
        for before in all_items(db, "note_"):   # 지난 회의의 액션을 다시 살림
            if before.get("next") == note["id"] and not before.get("deleted"):
                put("note_", before["id"], {**before, "next": "", "push": before.get("pushBefore", True)})

    change("회의록 삭제", edit)
    return {}


def note_state(body):
    """상단 고정(이 PC에만)과 종료. 종료한 기록은 보관함에서 봅니다."""
    keys = [k for k in ("pinned", "closed") if k in body]
    if not keys:
        raise AppError("알 수 없는 작업이에요.")

    def edit(db, put):
        note = live_note(db, body.get("id"))
        if "pinned" in body:
            note = {**note, "pinned": bool(body["pinned"])}
        if "closed" in body:
            note = {**note, "status": "종료" if body["closed"] else ""}
        put("note_", note["id"], note)

    if keys[0] == "pinned":
        label = "회의록 상단 고정" if body["pinned"] else "회의록 고정 해제"
    else:
        label = "회의록 종료" if body["closed"] else "회의록 다시 열기"
    change(label, edit)
    return {}


# 본문의 체크박스 줄: "[ ] 할 일", "- [x] 끝난 일" (화면의 BOX 와 같은 기준)
NOTE_BOX = re.compile(r"^(\s*(?:[-*•]\s*)?)\[([ xXvV✔]?)\](?=\s|$)(.*)$")


def check_line(body):
    """본문에 적은 체크박스 한 줄의 표시를 바꿈. 할 일 목록과는 상관없이 글 안에만 남습니다."""
    key = body.get("key")
    if key not in NOTE_TEXTS:
        raise AppError("알 수 없는 칸이에요.")

    def edit(db, put):
        note = live_note(db, body.get("id"))
        lines = note.get(key, "").split("\n")
        at = body.get("line")
        if not isinstance(at, int) or not 0 <= at < len(lines) or lines[at] != body.get("text") or not NOTE_BOX.match(lines[at]):
            raise AppError("그 사이 내용이 바뀌었어요. 다시 눌러 주세요.")
        found = NOTE_BOX.match(lines[at])
        lines[at] = f"{found[1]}[{'x' if body.get('done') else ' '}]{found[3]}"
        put("note_", note["id"], {**note, key: "\n".join(lines)})

    change("메모 체크 변경", edit)
    return {}


def edit_line(body):
    """본문의 한 줄을 고치거나(value) 지움. 화면에서 본 줄(text)과 같을 때만."""
    key = body.get("key")
    if key not in NOTE_TEXTS:
        raise AppError("알 수 없는 칸이에요.")
    value = body.get("value")
    if value is not None:
        value = clean_section(key, " ".join(str(value).splitlines()))
        if not value.strip():
            raise AppError("내용을 적어 주세요.")

    def edit(db, put):
        note = live_note(db, body.get("id"))
        lines = note.get(key, "").split("\n")
        at = body.get("line")
        if not isinstance(at, int) or not 0 <= at < len(lines) or lines[at] != body.get("text"):
            raise AppError("그 사이 내용이 바뀌었어요. 창을 닫고 다시 해 주세요.")
        lines[at:at + 1] = [] if value is None else [value]
        put("note_", note["id"], {**note, key: trim_block(lines, NOTE_BODY_LIMIT)})

    change("회의록 줄 삭제" if value is None else "회의록 줄 수정", edit)
    return {}


def edit_item(body):
    """미결·액션 한 항목을 고치거나 지움."""
    remove = bool(body.get("remove"))
    values = {}
    for key, limit in (("text", 300), ("owner", 60)):
        if key in body:
            values[key] = plain_part(clean_text(body[key], limit))
    if "due" in body:
        values["due"] = clean_date(body["due"])
    if not remove and "text" in values and not values["text"]:
        raise AppError("내용을 적어 주세요.")

    def edit(db, put):
        note = live_note(db, body.get("id"))
        key = next((k for k in NOTE_LISTS if any(i["id"] == body.get("itemId") for i in note[k])), None)
        if key is None:
            raise AppError("이미 빠진 항목이에요.")
        items = [i if i["id"] != body.get("itemId") else {**i, **values} for i in note[key]
                 if not (remove and i["id"] == body.get("itemId"))]
        put("note_", note["id"], {**note, key: items})

    change("미결·액션 삭제" if remove else "미결·액션 수정", edit)
    return {}


def check_item(body):
    def edit(db, put):
        note = json.loads(dumps(live_note(db, body.get("id"))))
        item = next((i for key in NOTE_LISTS for i in note[key] if i["id"] == body.get("itemId")), None)
        if item is None:
            raise AppError("이미 빠진 항목이에요.")
        item["done"] = bool(body.get("done"))
        put("note_", note["id"], note)

    change("미결·액션 완료 변경", edit)
    return {}


# ---------------------------------------------------------------- 업무일지
DIARY_LIMIT = 4000
DIARY_CATS = ("계약", "기성", "기계", "설계", "양중", "공사관리", "시운전")   # 공정 태그의 처음 목록. 설정에서 고침


def diary_meta(db):
    saved = read_item(db, "diarymeta", "meta") or {}
    # pjts: PJT 이름 → 착수(계약) 날짜, miles: PJT 이름 → 마일스톤 [{name, date, mine}]
    return {"cats": saved.get("cats", list(DIARY_CATS)), "pjts": saved.get("pjts", {}), "miles": saved.get("miles", {})}


def name_list(values, limit, count):
    names = []
    for value in values if isinstance(values, list) else []:
        name = clean_text(value, limit)
        if name and name not in names:
            names.append(name)
    return names[:count]


def save_diary(body):
    """업무일지 한 건. 날짜와 내용은 필수. PJT·공정 태그·참고(★)·업무·관련인은 선택."""
    day = clean_date(body.get("date"))
    text = clean_block(body.get("text"), DIARY_LIMIT)
    if not day:
        raise AppError("날짜를 골라 주세요.")
    if not text:
        raise AppError("내용을 적어 주세요.")
    values = {"date": day, "text": text, "task": clean_text(body.get("task"), 100), "person": clean_text(body.get("person"), 100),
              "pjt": clean_text(body.get("pjt"), 60), "cats": name_list(body.get("cats"), 30, 10), "star": bool(body.get("star"))}
    if "pjt" not in body and body.get("id"):   # 고칠 때 PJT를 안 보내면 원래 PJT 그대로
        values.pop("pjt")
    elif not values["pjt"]:
        raise AppError("먼저 [+ PJT 추가]로 프로젝트를 만든 뒤 적어 주세요.")
    if "issue" in body:   # 이슈로 등록한 기록이면 그 이슈의 번호표(id)
        values["issue"] = clean_text(body.get("issue"), 40)
    item_id = body.get("id")

    def edit(db, put):
        if item_id:
            old = read_item(db, "diary", item_id)
            if not old:
                raise AppError("이미 삭제한 기록이에요.")
            put("diary", item_id, {**old, **values})
        else:
            new_id = secrets.token_hex(6)
            put("diary", new_id, {"id": new_id, **values, "created": now_text()})
            return {"id": new_id}
        return {"id": item_id}

    return change("업무일지 수정" if item_id else "업무일지 추가", edit)


def delete_diary(body):
    def edit(db, put):
        if not read_item(db, "diary", body.get("id")):
            raise AppError("이미 삭제한 기록이에요.")
        put("diary", body.get("id"), None)

    change("업무일지 삭제", edit)
    return {}


def save_diary_meta(body):
    """공정 태그 목록(cats), PJT의 착수일(pjt + start), 마일스톤(pjt + miles), PJT 이름 바꾸기(pjt + rename),
    새 PJT(pjt + add [+ start]), PJT 없던 옛 기록을 PJT로(pjt + adopt)."""
    cats = name_list(body.get("cats"), 30, 20) if "cats" in body else None
    if cats is not None and not cats:
        raise AppError("태그를 한 개 이상 남겨 주세요.")
    pjt = clean_text(body.get("pjt"), 60)
    rename = clean_text(body.get("rename"), 60)
    start = clean_date(body.get("start"))
    if "rename" in body and not rename:
        raise AppError("새 이름을 적어 주세요.")
    miles = None
    if "miles" in body:
        if not isinstance(body["miles"], list) or len(body["miles"]) > 40:
            raise AppError("마일스톤은 40개까지 적을 수 있어요.")
        miles = []
        for row in body["miles"]:
            row = row if isinstance(row, dict) else {}
            name = clean_text(row.get("name"), 60)
            if name:
                miles.append({"name": name, "date": clean_date(row.get("date")), "mine": bool(row.get("mine"))})

    def edit(db, put):
        meta = diary_meta(db)
        if cats is not None:
            meta["cats"] = cats
        if pjt and body.get("add"):   # 새 PJT: 착수일은 몰라도 만들 수 있음(빈 글자로 등록)
            known = set(meta["pjts"]) | {i.get("pjt") for i in all_items(db, "diary")}
            if pjt in known:
                raise AppError("이미 있는 PJT 이름이에요.")
            meta["pjts"][pjt] = start
        elif pjt and "start" in body:
            meta["pjts"][pjt] = start   # 지워도 PJT 자체는 남김
        if pjt and body.get("adopt"):   # PJT가 없던 옛 기록을 이 PJT로
            for item in all_items(db, "diary"):
                if not item.get("pjt"):
                    put("diary", item["id"], {**item, "pjt": pjt})
        if pjt and miles is not None:
            if miles:
                meta["miles"][pjt] = miles
            else:
                meta["miles"].pop(pjt, None)
        if pjt and rename and rename != pjt:
            if rename in meta["pjts"]:
                raise AppError("이미 있는 PJT 이름이에요.")
            if pjt in meta["pjts"]:
                meta["pjts"][rename] = meta["pjts"].pop(pjt)
            if pjt in meta["miles"]:
                meta["miles"][rename] = meta["miles"].pop(pjt)
            for item in all_items(db, "diary"):
                if item.get("pjt") == pjt:
                    put("diary", item["id"], {**item, "pjt": rename})
        put("diarymeta", "meta", {"id": "meta", **meta})

    change("업무일지 설정", edit)
    return {}


# ---- PJT 수행결과 보고서(PPT): 표지 요약, 가로 타임라인, 마일스톤 표, ★ 기록 표
def pbox(number, x, y, w, h, *rest, **more):
    return ppt_box(number, int(x), int(y), max(1, int(w)), max(1, int(h)), *rest, **more)


def deck_pjt_miles(meta, name):
    start = meta["pjts"].get(name, "")
    items = ([{"name": "착수(계약)", "date": start, "mine": True}] if start else []) + [dict(m) for m in meta["miles"].get(name, [])]
    return start, items


def deck_timeline(name, start, miles, stars, today):
    """가로 타임라인 한 장: 위는 마일스톤 이름표, 아래는 ★ 기록(날짜·짧은 제목)."""
    dated = [m for m in miles if m.get("date")]
    days = [m["date"] for m in dated] + [e["date"] for e in stars]
    if not days:
        return None
    first, last = min(days), max(days)
    index = lambda d: int(d[:4]) * 12 + int(d[5:7]) - 1
    months = index(last) - index(first) + 1
    left, width = 40, 880
    unit = width / months

    def x_of(day):
        year, month, d = int(day[:4]), int(day[5:7]), int(day[8:10])
        size = (date(year + month // 12, month % 12 + 1, 1) - date(year, month, 1)).days
        return left + (index(day) - index(first) + (d - 1) / size) * unit

    def lanes_for(items, up):
        ends, placed = [], []
        for item in sorted(items, key=lambda i: i["x1"]):
            lane = next((n for n, end in enumerate(ends) if item["x1"] > end + 4), len(ends))
            if lane == len(ends):
                ends.append(0)
            ends[lane] = item["x2"]
            placed.append({**item, "lane": lane})
        return placed, len(ends)

    ups = []
    for m in dated:
        label = m["name"]
        w = min(300, text_units(label) * 10.5 + 26)
        x = x_of(m["date"])
        x1 = max(left - 20, min(x - w / 2, 940 - w))
        ups.append({"m": m, "label": label, "x": x, "w": w, "x1": x1, "x2": x1 + w})
    downs = []
    for e in stars:
        line = " ".join(e["text"].split("\n")[0].split())
        short = line if len(line) <= 16 else line[:15] + "…"
        stamp = e["date"][5:].replace("-", "/")
        w = text_units(stamp + "  " + short) * 10 + 20
        x = x_of(e["date"])
        flip = x + 3 + w > 950
        downs.append({"e": e, "stamp": stamp, "short": short, "x": x, "w": w, "flip": flip,
                      "x1": x - 3 - w if flip else x, "x2": x if flip else x + 3 + w})
    ups, up_lanes = lanes_for(ups, True)
    downs, down_lanes = lanes_for(downs, False)
    up_lanes = max(1, min(up_lanes, 5))
    UP, DOWN = 34, 30
    axis = 76 + up_lanes * UP + 24
    max_down = max(1, int((500 - axis - 44) // DOWN))
    shapes, stems, labels, n = [], [], [], 100
    SOFT, STEM = "C9D2DC", "B4BFCC"
    shapes.append(pbox(n, left - 14, axis - 3, width + 28, 7, [], fill="D5DDE7", round_=50000, shine=True, shadow=True)); n += 1
    step = max(1, -(-months // 14))
    for i in range(months + 1):
        mi = index(first) + i
        x = left + i * unit
        if i % step == 0:
            text = f"{mi // 12}.{mi % 12 + 1}" if (i == 0 or mi % 12 == 0) else f"{mi % 12 + 1}월"
            shapes.append(pbox(n, x - 20, axis + 8, 40, 16, [(text, 9, GRAY, False)], align="ctr")); n += 1
    for item in ups:
        mine = item["m"]["mine"]
        lane = min(item["lane"], up_lanes - 1)
        y = axis - 18 - (lane + 1) * UP + 14
        stems.append(pbox(n, item["x"], y + 22, 1, axis - y - 22, [], fill=NAVY if mine else STEM)); n += 1
        labels.append(pbox(n, item["x1"], y, item["w"], 24, [(item["m"]["name"], 10.5, "FFFFFF" if mine else GRAY, mine)],
                           fill=NAVY if mine else "E4EAF1", align="ctr", round_=50000, shine=True, shadow=True)); n += 1
        labels.append(pbox(n, item["x"] - 6, axis - 6, 13, 13, [], fill=NAVY if mine else "8A97A6", shine=True, shadow=True)); n += 1
        labels[-1] = labels[-1].replace('prst="rect"', 'prst="diamond"', 1)
    hidden = 0
    for item in downs:
        if item["lane"] >= max_down:
            hidden += 1
            stems.append(pbox(n, item["x"], axis + 2, 1, 6, [], fill=STEM)); n += 1
            continue
        y = axis + 38 + item["lane"] * DOWN
        stems.append(pbox(n, item["x"], axis + 4, 1, y - axis - 4 + 8, [], fill=STEM)); n += 1
        flip = item["flip"]
        labels.append(pbox(n, item["x"] - 5, axis - 5, 11, 11, [], fill=ORANGE, shine=True, shadow=True)); n += 1
        labels[-1] = labels[-1].replace('prst="rect"', 'prst="diamond"', 1)
        labels.append(pbox(n, item["x"] - 3 - item["w"] if flip else item["x"] + 3, y, item["w"], 20,
                           [(item["stamp"] + "  ", 10, ORANGE, True)], fill="FFFFFF", align="r" if flip else "l",
                           round_=30000, border="E1E7EE", shadow=True))
        labels[-1] = labels[-1].replace("</a:r></a:p>", "</a:r>" + ppt_run(item["short"], 10, INK, False) + "</a:p>", 1); n += 1
    shapes += stems + labels
    if first <= today <= last:
        x = x_of(today)
        shapes.append(pbox(n, x, axis - 14, 1, 26, [], fill=RED)); n += 1
        shapes.append(pbox(n, x - 18, axis - 32, 36, 16, [("오늘", 9, "FFFFFF", True)], fill=RED, align="ctr", round_=50000, shine=True, shadow=True)); n += 1
    legend = "진한 칸 = 내 업무 마일스톤   옅은 칸 = 참고용   주황 날짜 = ★ 기록"
    if hidden:
        legend += f"   (겹친 기록 {hidden}건은 뒤쪽 표에 있어요)"
    shapes.append(pbox(n, 30, 508, 760, 18, [(legend, 9, GRAY, False)], align="l"))
    side = f"착수 {start}" if start else "착수일 미입력"
    return ppt_page(f"타임라인 — {name}", side, shapes)


def deck_pjt(name, start, miles, stars, entries, cats, today):
    title_name = name or "(PJT 없음)"
    pages = []
    # 1) 요약
    files = sum(len(e.get("files", [])) for e in stars)
    now_months = months_since(start, today) if start else ""
    cards = (("착수(계약)", start or "-", NAVY), ("진행", now_months or "-", NAVY), ("마일스톤", f"{len(miles)}개", NAVY),
             ("★ 기록", f"{len(stars)}건", ORANGE), ("전체 일지", f"{sum(1 for e in entries if e.get('pjt', '') == name)}건", NAVY),
             ("증빙 파일", f"{files}개", NAVY))
    shapes, n = [], 10
    for i, (label, value, color) in enumerate(cards):
        shapes.append(ppt_box(n, 24 + i * 153, 78, 147, 78, [(label, 12, GRAY, False), (value, 22, color, True)], fill="FFFFFF",
                              align="ctr", round_=9000, shadow=True, border="E1E7EE")); n += 1
        shapes.append(ppt_box(n, 24 + i * 153 + 12, 78, 123, 4, [], fill=color, round_=50000)); n += 1
    shapes.append(ppt_box(30, 24, 170, 400, 24, [("공정별 ★ 기록", 13, NAVY, True)]))
    order = [*cats, "기타"]
    counts = {c: 0 for c in order}
    for e in stars:
        for c in (e.get("cats") or ["기타"]):
            counts[c if c in counts else "기타"] += 1
    used = [(c, counts[c]) for c in order if counts[c]]
    widths = [300, 120]
    rows = [header_row(("공정", "★ 기록"))] + [(21, [([(c, 10, INK, False)], "l", "FFFFFF"), ([(f"{v}건", 10, INK, True)], "ctr", "FFFFFF")]) for c, v in used[:16]]
    shapes.append(ppt_table(31, 24, 198, widths, rows))
    pages.append(ppt_page(f"PJT 수행결과 보고 — {title_name}", f"기준일 {today}", shapes))
    # 2) 타임라인
    page = deck_timeline(title_name, start, miles, stars, today)
    if page:
        pages.append(page)
    # 3) 마일스톤 표
    if miles:
        ordered = sorted(miles, key=lambda m: (not m.get("date"), m.get("date", ""), m["name"]))
        widths = [100, 70, 110, 640]
        head = header_row(("날짜", "착수 후", "구분", "마일스톤"))
        rows = [head] + [(22, [([(m["date"] or "미정", 9.5, INK, False)], "ctr", "FFFFFF"),
                                ([(months_since(start, m["date"]) if start and m["date"] else "-", 9.5, INK, False)], "ctr", "FFFFFF"),
                                ([("내 업무" if m["mine"] else "참고용", 9.5, ORANGE if m["mine"] else GRAY, m["mine"])], "ctr", "FFFFFF"),
                                ([(m["name"], 9.5, INK, m["mine"])], "l", "FFFFFF")]) for m in ordered]
        per = 18
        for k in range(0, len(rows) - 1, per):
            pages.append(ppt_page(f"마일스톤 — {title_name}", f"{len(miles)}개", [ppt_table(31, 20, 70, widths, [head] + rows[1:][k:k + per])]))
    # 4) ★ 기록 표
    widths = [64, 52, 110, 566, 128]
    head = header_row(("날짜", "착수 후", "공정", "내용", "증빙 파일"))
    table, used_h = [head], head[0]
    sheets = []
    for number, e in enumerate(stars, 1):
        fill = "FFFFFF" if number % 2 else "F8FAFC"
        parts = [([(e["date"][2:].replace("-", "."), 9, INK, True)], "ctr"),
                 ([(months_since(start, e["date"]) if start else "-", 9, INK, False)], "ctr"),
                 ([(line, 9, INK, False) for line in wrap_text(", ".join(e.get("cats", [])) or "-", widths[2], 9, 3)], "l"),
                 ([(line, 9, INK, False) for line in wrap_text(e["text"], widths[3], 9, 8)], "l"),
                 ([(line, 8, NAVY, False) for line in wrap_text("\n".join(file_names(e)) or "-", widths[4], 8, 4)], "l")]
        tall = max([sum(s * 1.25 for _, s, _, _ in lines) for lines, _ in parts] + [14]) + 8
        row = (tall, [(lines or [("", 9, INK, False)], align, fill) for lines, align in parts])
        if len(table) > 1 and used_h + tall > 424:
            sheets.append(table)
            table, used_h = [head], head[0]
        table.append(row)
        used_h += tall
    sheets.append(table)
    for k, rows in enumerate(sheets, 1):
        pages.append(ppt_page(f"★ 기록 — {title_name}", f"{len(stars)}건 · {k}/{len(sheets)}", [ppt_table(31, 20, 70, widths, rows)]))
    return pages


def diary_deck(chosen, meta, entries, pjt):
    today = date.today().isoformat()
    names = [pjt] if pjt else sorted({e.get("pjt", "") for e in chosen}, key=lambda s: (s == "", s))
    pages = []
    for name in names:
        start, miles = deck_pjt_miles(meta, name)
        stars = [e for e in chosen if e.get("pjt", "") == name]
        pages += deck_pjt(name, start, miles, stars, entries, meta["cats"], today)
    return pages


DIARY_SHEET = (("PJT", 18), ("날짜", 12), ("착수 후", 9), ("공정 태그", 22), ("업무", 20), ("관련인", 18), ("내용", 72), ("증빙 파일", 36))
MILE_SHEET = (("PJT", 18), ("마일스톤", 28), ("날짜", 12), ("착수 후", 9), ("내 업무", 9))


def months_since(start, day):
    if not (real_date(start) and real_date(day)):
        return ""
    (y1, m1, d1), (y2, m2, d2) = ((int(x) for x in v.split("-")) for v in (start, day))
    n = (y2 - y1) * 12 + (m2 - m1) - (1 if d2 < d1 else 0)
    return "착수 전" if n < 0 else f"M+{n}"


def diary_report(body):
    """★ 표시한 일지를 PJT별로 모은 'PJT수행결과' 엑셀. PJT를 고르면 그 PJT만."""
    pjt = clean_text(body.get("pjt"), 60)
    with LOCK, database() as db:
        meta, entries = diary_meta(db), all_items(db, "diary")
    chosen = sorted((e for e in entries if e.get("star") and (not pjt or e.get("pjt") == pjt)),
                    key=lambda e: (e.get("pjt") or "~", e["date"], e.get("created", "")))
    if not chosen:
        raise AppError("★ 표시한 기록이 없어요. 다시 보고 싶은 기록에 ★를 달아 주세요.")
    if body.get("form") == "pptx":
        pages = diary_deck(chosen, meta, entries, pjt)
        return report_file("PJT보고서", "pptx", make_pptx(pages), len(pages), len(chosen))
    rows = [[(e.get("pjt", ""), 2), (e["date"], 4), (months_since(meta["pjts"].get(e.get("pjt"), ""), e["date"]), 3),
             (", ".join(e.get("cats", [])), 2), (e.get("task", ""), 2), (e.get("person", ""), 2), (e["text"], 9), ("\n".join(file_names(e)), 9)] for e in chosen]
    names = [pjt] if pjt else sorted({e.get("pjt") for e in chosen if e.get("pjt")})
    miles = []
    for name in names:
        start = meta["pjts"].get(name, "")
        items = ([{"name": "착수(계약)", "date": start, "mine": True}] if start else []) + meta["miles"].get(name, [])
        miles += [[(name, 2), (m["name"], 2), (m.get("date", ""), 4), (months_since(start, m.get("date", "")), 3), ("●" if m.get("mine") else "", 3)]
                  for m in sorted(items, key=lambda m: m.get("date") or "9999")]
    sheets = [("PJT수행결과", DIARY_SHEET, rows)] + ([("마일스톤", MILE_SHEET, miles)] if miles else [])
    return report_file("PJT보고서", "xlsx", make_xlsx(sheets), len(sheets), len(chosen))


# ---------------------------------------------------------------- 화면 요청 처리
GET_ROUTES = {"state": get_state, "data": dashboard_data}
# ---------------------------------------------------------------- 일정앱 연동 (할 일·일정만, 양쪽 맞추기)
# 이 연동은 할 일·일정(kind todo)만 오갑니다. 회의록·일지·장비·이슈·안전품질은 PC 밖으로 나가지 않습니다.
# 반복 항목은 양쪽의 반복 방식이 달라 이 PC에만 둡니다.
API = "https://api.ticktick.com/open/v1"
SYNC_LOCK = threading.Lock()
SYNC_GONE_LIMIT = 5      # 일정앱에서 사라진 항목이 이보다 많고 절반을 넘으면 멈춤
SYNC_WHEN = ("date", "endDate", "start", "end")
SYNC_GROUPS = (("title", ("title",)), ("when", SYNC_WHEN), ("important", ("important",)),
               ("memo", ("memo", "place")), ("done", ("done",)))
_session = None
_time_zone = None


class _Blob(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("pb", ctypes.POINTER(ctypes.c_char))]


def _dpapi(data, protect):
    """윈도우 기본 암호화(DPAPI). 같은 PC의 같은 윈도우 계정에서만 풀립니다."""
    buf = ctypes.create_string_buffer(data, len(data))
    src = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out = _Blob()
    crypt32 = ctypes.windll.crypt32
    func = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    if not func(ctypes.byref(src), None, None, None, None, 0, ctypes.byref(out)):
        raise AppError("토큰 암호화 처리에 실패했어요. 설정에서 다시 연결해 주세요.")
    try:
        return ctypes.string_at(out.pb, out.cb)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pb)


def read_token():
    path = DATA / "token.bin"
    if not path.exists():
        return None
    try:
        return _dpapi(path.read_bytes(), False).decode("ascii")
    except (AppError, ValueError):
        return None


def write_token(token):
    DATA.mkdir(parents=True, exist_ok=True)
    (DATA / "token.bin").write_bytes(_dpapi(token.encode("ascii"), True))


_WINHTTP_ERRORS = {
    12002: "시간 초과", 12007: "서버 이름을 찾지 못함", 12029: "서버에 연결할 수 없음",
    12030: "연결이 끊어짐", 12166: "프록시 설정 스크립트 오류", 12167: "프록시 설정 스크립트를 받지 못함",
    12175: "보안 인증서 오류", 12180: "프록시 자동 검색 실패",
}


def _winhttp_library():
    lib = ctypes.WinDLL("winhttp", use_last_error=True)
    handle, text, dword, pointer = ctypes.c_void_p, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p
    signatures = {
        "WinHttpOpen": (handle, [text, dword, text, text, dword]),
        "WinHttpSetTimeouts": (wintypes.BOOL, [handle] + [ctypes.c_int] * 4),
        "WinHttpConnect": (handle, [handle, text, wintypes.WORD, dword]),
        "WinHttpOpenRequest": (handle, [handle, text, text, text, text, pointer, dword]),
        "WinHttpSetOption": (wintypes.BOOL, [handle, dword, pointer, dword]),
        "WinHttpSendRequest": (wintypes.BOOL, [handle, text, dword, pointer, dword, dword, ctypes.c_size_t]),
        "WinHttpReceiveResponse": (wintypes.BOOL, [handle, pointer]),
        "WinHttpQueryHeaders": (wintypes.BOOL, [handle, dword, text, pointer, pointer, pointer]),
        "WinHttpReadData": (wintypes.BOOL, [handle, pointer, dword, pointer]),
        "WinHttpCloseHandle": (wintypes.BOOL, [handle]),
    }
    for name, (result, arguments) in signatures.items():
        function = getattr(lib, name)
        function.restype, function.argtypes = result, arguments
    return lib


def _check(result):
    if not result:
        code = ctypes.get_last_error()
        raise OSError(f"{_WINHTTP_ERRORS.get(code, '통신 오류')}, 코드 {code}")
    return result


def web_request(method, url, headers, data=None):
    """(상태 코드, 본문). 연결 자체가 안 되면 OSError. 회사 프록시 설정을 따름."""
    global _session
    lib = _winhttp_library()
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.hostname != "api.ticktick.com":
        raise OSError("허용된 주소가 아님")
    with LOCK:
        if _session is None:
            session = _check(lib.WinHttpOpen("work-dashboard", 4, None, None, 0))  # 4 = 자동 프록시
            _check(lib.WinHttpSetTimeouts(session, 15000, 15000, 15000, 15000))
            _session = session
    connection = request = None
    try:
        connection = _check(lib.WinHttpConnect(_session, parts.hostname, parts.port or 443, 0))
        path = parts.path + ("?" + parts.query if parts.query else "")
        request = _check(lib.WinHttpOpenRequest(connection, method, path, None, None, None, 0x00800000))
        never = wintypes.DWORD(0)   # 다른 주소로 넘기는 응답은 따라가지 않음 (토큰이 다른 곳으로 가지 않도록)
        _check(lib.WinHttpSetOption(request, 88, ctypes.byref(never), ctypes.sizeof(never)))
        lines = "".join(f"{name}: {value}\r\n" for name, value in headers.items())
        payload = ctypes.create_string_buffer(data, len(data)) if data else None
        length = len(data) if data else 0
        _check(lib.WinHttpSendRequest(request, lines, 0xFFFFFFFF, payload, length, length, 0))
        _check(lib.WinHttpReceiveResponse(request, None))
        status, size = wintypes.DWORD(0), wintypes.DWORD(ctypes.sizeof(wintypes.DWORD))
        _check(lib.WinHttpQueryHeaders(request, 19 | 0x20000000, None, ctypes.byref(status), ctypes.byref(size), None))
        chunks, total = [], 0
        buffer, read = ctypes.create_string_buffer(65536), wintypes.DWORD(0)
        while True:
            _check(lib.WinHttpReadData(request, buffer, len(buffer), ctypes.byref(read)))
            if not read.value:
                break
            chunks.append(buffer.raw[:read.value])
            total += read.value
            if total > 20_000_000:
                raise OSError("응답이 너무 큼")
        return status.value, b"".join(chunks)
    finally:
        for item in (request, connection):
            if item:
                lib.WinHttpCloseHandle(item)


def ticktick(method, path, token, payload=None):
    headers, data = {"Authorization": "Bearer " + token}, None
    if payload is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
        data = dumps(payload).encode("utf-8")
    try:
        status, body = web_request(method, API + path, headers, data)
    except OSError as error:
        raise AppError(f"일정앱에 연결하지 못했어요. 인터넷이나 회사 보안 설정을 확인해 주세요. ({error})")
    if status == 401:
        raise AppError("일정앱 토큰이 올바르지 않거나 만료됐어요. 설정에서 다시 연결해 주세요.", 401)
    if status == 407:
        raise AppError("회사 프록시가 로그인을 요구해 연결하지 못했어요. IT 담당 부서에 문의해 주세요. (HTTP 407)", 407)
    if status == 429:
        raise AppError("일정앱 요청이 너무 많아요. 잠시 뒤에 다시 해 주세요.", 429)
    if not 200 <= status < 300:
        raise AppError(f"일정앱이 오류를 돌려줬어요. (HTTP {status})", status)
    if not body.strip():
        return None
    try:
        return json.loads(body.decode("utf-8"))
    except ValueError:
        raise AppError("일정앱 대신 다른 응답이 왔어요. 회사 보안 장비가 접속을 막는지 확인해 주세요.")


def plain(name):
    return (name or "").replace("\ufe0f", "").strip()


def parse_time(text):
    if not text:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S.%f%z"):
        try:
            return datetime.strptime(text, fmt).astimezone()  # PC 시간대로 변환
        except ValueError:
            pass
    return None


PLACE_LINE = re.compile(r"\s*장소\s*[:：](.*)")


def split_place(text):
    """일정앱에는 장소 칸이 없어 설명의 첫 줄 "장소: …" 로 둠. (장소, 나머지 글)."""
    first, _, rest = str(text or "").partition("\n")
    found = PLACE_LINE.fullmatch(first.rstrip("\r"))
    place = clean_text(found[1], 200) if found else ""
    return (place, rest) if place else ("", str(text or ""))


def join_place(place, memo):
    place = clean_text(place, 200)
    if not place:
        return memo
    return f"장소: {place}\n{memo}" if memo else f"장소: {place}"


def remote_view(task, kind):
    """일정앱 항목을 PC의 할 일·일정 모양으로."""
    first, due = parse_time(task.get("startDate")), parse_time(task.get("dueDate"))
    begin, last = first or due, due or first
    view = {"title": clean_text(task.get("title")) or "(제목 없음)", "date": "", "endDate": "", "start": "", "end": "",
            "important": (task.get("priority") or 0) >= 5, "place": "", "memo": "", "done": task.get("status", 0) == 2}
    if begin:
        midnight = last > begin and (last.hour, last.minute) == (0, 0)   # 끝 시각이 0시면 전날까지
        last_day = (last - timedelta(days=1)).date() if midnight else last.date()
        last_day = max(last_day, begin.date())
        view["date"], view["endDate"] = begin.date().isoformat(), last_day.isoformat()
        if not task.get("isAllDay"):
            view["start"] = begin.strftime("%H:%M")
            if last > begin:
                view["end"] = "23:59" if midnight else last.strftime("%H:%M")
    text = str(task.get("content") or task.get("desc") or "").replace("\r\n", "\n")
    if kind == "event":
        view["place"], text = split_place(text)
    view["memo"] = text[:20000]
    return view


def local_view(item):
    return {"title": item["title"], "date": item["date"], "endDate": item["endDate"], "start": item["start"],
            "end": item["end"], "important": bool(item["important"]), "place": item["place"], "memo": item["memo"],
            "done": bool(item["done"])}


def time_zone(token):
    global _time_zone
    if _time_zone is None:
        try:
            _time_zone = (ticktick("POST", "/preference", token) or {}).get("timeZone") or ""
        except AppError:
            return ""
    return _time_zone


def remote_body(view, kind, project, token, base=None):
    """PC 값으로 일정앱 항목 본문을 만듦. 날짜를 지운 경우는 일정앱 날짜를 그대로 둠."""
    body = dict(base or {})
    body.update(title=view["title"], projectId=project, priority=5 if view["important"] else 0,
                content=join_place(view["place"], view["memo"]) if kind == "event" else view["memo"])
    body.pop("desc", None)
    day = view["date"]
    if day:
        stamp = lambda d, clock="": datetime.fromisoformat(f"{d}T{clock or '00:00'}").astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")
        last = view["endDate"] or day
        if not view["start"]:   # 여러 날 종일 일정은 마지막 날의 다음 날 0시가 끝
            until = day if last == day else (date.fromisoformat(last) + timedelta(days=1)).isoformat()
            body.update(isAllDay=True, startDate=stamp(day), dueDate=stamp(until))
        else:
            body.update(isAllDay=False, startDate=stamp(day, view["start"]),
                        dueDate=stamp(last, view["end"] or view["start"]))
        if not body.get("timeZone"):
            zone = time_zone(token)
            if zone:
                body["timeZone"] = zone
        if kind == "event" and view["start"] and not base:   # 시간이 있는 새 일정은 15분 전 알림도 같이 (이미 있는 항목의 알림은 건드리지 않음)
            body["reminders"] = ["TRIGGER:-PT15M"]
    return body


def sync_projects(token, config):
    lists = ticktick("GET", "/project", token) or []
    found = {}
    for kind, key in (("task", "sync_task_list"), ("event", "sync_event_list")):
        name = plain(config[key])
        match = [p for p in lists if plain(p.get("name")) == name]
        if not match:
            raise AppError(f"일정앱에 '{config[key]}' 목록이 없어요. 설정에서 목록 이름을 확인해 주세요.")
        found[kind] = match[0]["id"]
    if found["task"] == found["event"]:
        raise AppError("할 일 목록과 일정 목록은 서로 다른 목록이어야 해요.")
    return found


def fetch_task(token, project, task_id):
    try:
        return ticktick("GET", f"/project/{urllib.parse.quote(project, safe='')}/task/{urllib.parse.quote(task_id, safe='')}", token)
    except AppError as error:
        if error.status == 404:
            return None
        raise


def unlinked(item):
    """복제할 때는 일정앱과의 연결을 떼고 새 항목으로."""
    return {k: v for k, v in item.items() if k != "link"}


def sync_plan(token, projects):
    """바꿀 내용을 계산만 함 (쓰지 않음)."""
    remote, repeating = {}, 0
    for kind, project in projects.items():
        data = ticktick("GET", f"/project/{urllib.parse.quote(project, safe='')}/data", token) or {}
        for task in data.get("tasks") or []:
            if task.get("kind") == "NOTE" or task.get("status", 0) != 0:
                continue
            if task.get("repeatFlag"):
                repeating += 1
                continue
            remote[task["id"]] = (kind, task)
    with LOCK, database() as db:
        items, tombs = all_items(db, "todo"), all_items(db, "syncdel")
    gone_tasks = {t["t"] for t in tombs}
    live = {i["link"]["t"] for i in items if i.get("link")}
    plan = {"push_new": [], "push": [], "local": [], "delete_local": [], "relink": [], "pull_new": [],
            "tombs": [t for t in tombs if t["t"] not in live], "stale_tombs": [t for t in tombs if t["t"] in live],
            "repeating": repeating, "skipped": 0}
    for item in items:
        if item["kind"] not in projects or item["repeat"]:
            continue
        link, view = item.get("link"), local_view(item)
        if not link:
            if item["done"] or (item["kind"] == "event" and not item["date"]):
                continue
            plan["push_new"].append({"item": item, "view": view})
            continue
        found = remote.get(link["t"])
        task = found[1] if found else fetch_task(token, link["p"], link["t"])
        if task is None or task.get("deleted") or task.get("projectId", link["p"]) != link["p"] or \
                (found is None and task.get("status", 0) != 2):
            if view == link["snap"]:
                plan["delete_local"].append(item)
            else:
                plan["relink"].append({"item": item, "view": view})   # PC에서 고친 항목은 새로 올려 살림
            continue
        theirs, base, merged = remote_view(task, item["kind"]), link["snap"], dict(view)
        sent = False
        for _, keys in SYNC_GROUPS:
            if any(theirs[k] != base[k] for k in keys):
                merged.update({k: theirs[k] for k in keys})
            elif any(view[k] != base[k] for k in keys):
                sent = True
        entry = {"item": item, "merged": merged, "theirs": theirs, "task": task, "push": sent and merged != theirs}
        if merged != view or sent or merged != base:
            plan["push" if entry["push"] else "local"].append(entry)
    linked = live | gone_tasks
    for task_id, (kind, task) in remote.items():
        if task_id in linked:
            continue
        view = remote_view(task, kind)
        if kind == "event" and not view["date"]:
            plan["skipped"] += 1
            continue
        plan["pull_new"].append({"kind": kind, "project": projects[kind], "task": task, "view": view})
    return plan


def item_from_view(item, merged):
    new = {**item, **{k: merged[k] for k in ("title", "date", "endDate", "start", "end", "important", "place", "memo")}}
    new["day"] = date.fromisoformat(new["date"]).day if new["date"] else 0
    if not new["date"]:
        new["start"] = new["end"] = ""
    elif new["endDate"] < new["date"]:
        new["endDate"] = new["date"]
    new["done"] = (item["done"] or now_text()) if merged["done"] else ""
    return new


def sync_apply(token, projects, plan):
    stats = {"pulled": 0, "pushed": 0, "uploaded": 0, "downloaded": 0, "removed": 0, "errors": []}
    writes, deletes = {}, []

    def note(error):
        stats["errors"].append(str(error))

    for tomb in plan["tombs"]:
        try:
            ticktick("DELETE", f"/project/{tomb['p']}/task/{tomb['t']}", token)
        except AppError as error:
            if error.status != 404:
                note(error)
                continue
        deletes.append(("syncdel", tomb["id"]))
    deletes += [("syncdel", t["id"]) for t in plan["stale_tombs"]]
    for entry in (*plan["push_new"], *plan["relink"]):
        item, kind = entry["item"], entry["item"]["kind"]
        try:
            created = ticktick("POST", "/task", token, remote_body(entry["view"], kind, projects[kind], token)) or {}
            if item["done"] and created.get("id"):
                ticktick("POST", f"/project/{projects[kind]}/task/{created['id']}/complete", token)
        except AppError as error:
            note(error)
            continue
        writes[item["id"]] = (item, {**item, "link": {"p": projects[kind], "t": created["id"], "snap": entry["view"]}})
        stats["uploaded"] += 1
    for entry in (*plan["push"], *plan["local"]):
        item, merged, task, kind = entry["item"], entry["merged"], entry["task"], entry["item"]["kind"]
        project = item["link"]["p"]
        if entry["push"]:
            try:
                ticktick("POST", f"/task/{task['id']}", token, remote_body(merged, kind, project, token, task))
                if merged["done"] != entry["theirs"]["done"]:
                    if merged["done"]:
                        ticktick("POST", f"/project/{project}/task/{task['id']}/complete", token)
                    else:
                        ticktick("POST", f"/task/{task['id']}", token, {**remote_body(merged, kind, project, token, task), "status": 0})
            except AppError as error:
                note(error)
                continue
            stats["pushed"] += 1
        new = item_from_view(item, merged)
        new["link"] = {**item["link"], "snap": merged}
        if new != item:
            writes[item["id"]] = (item, new)
            if merged != local_view(item):
                stats["pulled"] += 1
    for entry in plan["pull_new"]:
        task, view, kind = entry["task"], entry["view"], entry["kind"]
        new_id = secrets.token_hex(8)
        base = {"id": new_id, "kind": kind, "repeat": "", "created": now_text(), "done": "", "date": "", "endDate": ""}
        item = item_from_view({**base, **{k: view[k] for k in ("title", "date", "endDate", "start", "end", "important", "place", "memo")}}, view)
        item["link"] = {"p": entry["project"], "t": task["id"], "snap": view}
        writes[new_id] = (None, item)
        stats["downloaded"] += 1
    with LOCK, database() as db:
        with db:
            for item_id, (before, after) in writes.items():
                if read_item(db, "todo", item_id) != before:
                    stats["errors"].append("동기화하는 사이 바뀐 항목은 다음에 맞춰요.")
                    continue
                if before is None:
                    after["order"] = next_order(db, "todo")
                write_item(db, "todo", item_id, after)
            for item in plan["delete_local"]:
                if read_item(db, "todo", item["id"]) == item:
                    write_item(db, "todo", item["id"], None)
                    stats["removed"] += 1
            for kind, item_id in deletes:
                write_item(db, kind, item_id, None)
    return stats


def sync_summary(plan):
    return {"uploaded": len(plan["push_new"]) + len(plan["relink"]), "pushed": len(plan["push"]),
            "downloaded": len(plan["pull_new"]), "removed": len(plan["delete_local"]),
            "pulled": len(plan["local"]), "repeating": plan["repeating"], "skipped": plan["skipped"],
            "deleted": len(plan["tombs"])}


def sync_now(body=None):
    """PC의 할 일·일정과 일정앱 목록을 서로 맞춤. dry 이면 계산만 해서 개수를 돌려줌."""
    config, token = load_config(), read_token()
    if not token or not config["sync_on"]:
        raise AppError("일정앱이 연결돼 있지 않아요. 설정에서 연결해 주세요.")
    if not SYNC_LOCK.acquire(blocking=False):
        raise AppError("지금 맞추는 중이에요. 잠시 뒤에 다시 해 주세요.")
    try:
        projects = sync_projects(token, config)
        plan = sync_plan(token, projects)
        summary = sync_summary(plan)
        linked = sum(1 for i in todos() if i.get("link"))
        if len(plan["delete_local"]) > SYNC_GONE_LIMIT and len(plan["delete_local"]) * 2 > linked:
            raise AppError(f"일정앱에서 사라진 항목이 {len(plan['delete_local'])}건이라 맞추기를 멈췄어요. "
                           "목록 이름이나 계정이 맞는지 확인해 주세요.")
        if body and body.get("dry"):
            return {"plan": {**summary, **request_sync(token, config, True)[0]}}
        stats = sync_apply(token, projects, plan)
        asked, ask_errors = request_sync(token, config, False)
        stats["errors"] += ask_errors
        summary.update(asked)
        with LOCK:
            config = load_config()
            config.update(sync_at=datetime.now().strftime("%m/%d %H:%M"),
                          sync_note="; ".join(dict.fromkeys(stats["errors"]))[:300])
            save_config(config)
            with database() as db:
                backup(db)
        return {"stats": stats, "plan": summary}
    finally:
        SYNC_LOCK.release()


def sync_status():
    config = load_config()
    return {"connected": bool(read_token()), "on": bool(config["sync_on"]), "taskList": config["sync_task_list"],
            "eventList": config["sync_event_list"], "at": config["sync_at"], "note": config["sync_note"],
            "requestOn": bool(config["sync_request_on"]), "requestList": config["sync_request_list"],
            "hidden": hidden_events(config)}


def hidden_events(config):
    """대시보드에서 숨긴 일정 (설정 화면에서 다시 보이게 할 수 있도록 제목과 날짜를 같이 줌)."""
    ids = [str(x) for x in config.get("hidden_events") or []]
    out = []
    with LOCK, database() as db:
        for item_id in ids:
            item = read_item(db, "todo", item_id)
            if item is not None and not item.get("done"):
                out.append({"id": item_id, "title": item["title"], "date": todo_row(item)["start"] or ""})
    return out


def hide_event(body):
    """일정 하나를 이 대시보드에서만 숨김 (또는 다시 보이게). 일정앱·네이버·삼성캘린더에는 아무 영향 없음."""
    item_id = str(body.get("id") or "")
    with LOCK, database() as db:
        item = read_item(db, "todo", item_id)
    if item is None or item["kind"] != "event":
        raise AppError("삭제됐거나 일정이 아니에요. 새로고침해 주세요.")
    config = load_config()
    ids = [str(x) for x in config.get("hidden_events") or [] if str(x) != item_id]
    if body.get("hide", True):
        ids.append(item_id)
    config["hidden_events"] = ids[-2000:]
    save_config(config)
    return {"hidden": len(config["hidden_events"])}


def sync_connect(body):
    """토큰은 이 PC 설정 창에서 직접 붙여 넣음. 암호화해 이 PC에만 저장."""
    token = str(body.get("token") or "").strip()
    task_list, event_list = clean_text(body.get("taskList"), 80), clean_text(body.get("eventList"), 80)
    if not task_list or not event_list:
        raise AppError("할 일 목록과 일정 목록 이름을 적어 주세요.")
    if token:
        if not re.fullmatch(r"[A-Za-z0-9_\-.]{10,200}", token):
            raise AppError("토큰 형식이 올바르지 않아요.")
    else:
        token = read_token()
        if not token:
            raise AppError("일정앱 토큰을 붙여 넣어 주세요.")
    config = load_config()
    config.update(sync_task_list=task_list, sync_event_list=event_list)
    sync_projects(token, config)   # 맞는 토큰·목록인지 먼저 확인
    write_token(token)
    config.update(sync_on=True)
    save_config(config)
    return sync_status()


def sync_disconnect(body):
    forget_remote_account()
    config = load_config()
    config.update(sync_on=False, sync_at="", sync_note="")
    save_config(config)
    with LOCK, database() as db:   # 연결 표시를 지워 다시 연결할 때 새로 맞춤
        with db:
            for item in all_items(db, "todo"):
                if item.get("link"):
                    write_item(db, "todo", item["id"], unlinked(item))
            for tomb in all_items(db, "syncdel"):
                write_item(db, "syncdel", tomb["id"], None)
            for item in all_items(db, "request"):
                if item.get("rlink"):
                    write_item(db, "request", item["id"], {k: v for k, v in item.items() if k != "rlink"})
    return sync_status()


# ---------------------------------------------------------------- 자료 접수 현황 맞추기 (요청 이름·기한·업체 이름·접수 여부만)
# 요청 하나 = 일정앱 목록의 할 일 하나, 업체 = 그 할 일의 체크 항목(체크 = 접수완료·해당없음).
# 보내는 것: 요청 이름, 기한, 업체 이름, 접수 여부. 비고·저장 폴더·업체별 메모·날짜는 보내지 않습니다.
# 일정앱에서 바뀌는 것은 업체 체크뿐입니다. 이름·기한·업체 추가/삭제는 PC가 기준입니다.
def request_view(item):
    return {"title": item["title"], "due": item["due"],
            "names": {t["name"]: t["status"] in (2, 3) for t in item["targets"]}}


def request_project(token, config, projects):
    name = plain(config["sync_request_list"])
    match = [p for p in ticktick("GET", "/project", token) or [] if plain(p.get("name")) == name]
    if not name or not match:
        raise AppError(f"일정앱에 '{config['sync_request_list']}' 목록이 없어요. 일정앱에서 목록을 만들거나 설정에서 이름을 확인해 주세요.")
    if match[0]["id"] in projects.values():
        raise AppError("자료 접수 목록은 할 일·일정 목록과 서로 다른 목록이어야 해요.")
    return match[0]["id"]


def request_body(view, project, token, base=None):
    shown = {"title": view["title"], "date": view["due"], "endDate": view["due"], "start": "", "end": "",
             "important": False, "place": "", "memo": ""}
    body = remote_body(shown, "task", project, token, base)
    body["content"] = (base or {}).get("content", "")       # 일정앱에서 적은 메모·중요 표시는 그대로 둠
    body["priority"] = (base or {}).get("priority", 0)
    old = {row.get("title"): row for row in (base or {}).get("items") or []}
    rows = []
    for number, (name, done) in enumerate(view["names"].items()):
        row = {"title": name, "status": 1 if done else 0, "sortOrder": number}
        if name in old and old[name].get("id"):
            row["id"] = old[name]["id"]
        rows.append(row)
    body["items"] = rows
    return body


def request_sync(token, config, dry):
    """(개수 요약, 오류 목록). 자료 접수 현황을 일정앱과 맞춤. dry 이면 계산만."""
    empty = {"requestUp": 0, "requestPush": 0, "requestPull": 0, "requestEnd": 0}
    if not config.get("sync_request_on"):
        return empty, []
    errors = []
    try:
        projects = sync_projects(token, config)
        project = request_project(token, config, projects)
        data = ticktick("GET", f"/project/{urllib.parse.quote(project, safe='')}/data", token) or {}
    except AppError as error:
        return empty, [str(error)]
    remote = {t["id"]: t for t in data.get("tasks") or []}
    with LOCK, database() as db:
        items = all_items(db, "request")
    new, push, local, finish, delete, forget = [], [], [], [], [], []
    for item in items:
        link = item.get("rlink")
        if not link:
            if not item.get("deleted") and not item.get("closed") and item["targets"]:
                new.append(item)
            continue
        if link.get("off"):
            continue
        task = remote.get(link["t"])
        if task is None:
            try:
                task = fetch_task(token, link["p"], link["t"])
            except AppError as error:
                errors.append(str(error))
                continue
        alive = task is not None and not task.get("deleted") and task.get("projectId", link["p"]) == link["p"]
        if item.get("deleted"):
            (delete if alive and task.get("status", 0) == 0 else forget).append((item, task))
            continue
        if item.get("closed"):
            (finish if alive and task.get("status", 0) == 0 else forget).append((item, task))
            continue
        if not alive or task.get("status", 0) != 0:
            forget.append((item, task))   # 일정앱에서 지웠거나 끝낸 요청은 다시 만들지 않음
            continue
        view, snap = request_view(item), link["snap"]
        theirs = {row.get("title"): row.get("status", 0) == 1 for row in task.get("items") or []}
        final, pushed, pulled = {}, False, False
        for name, mine in view["names"].items():
            before = snap["names"].get(name)
            if name in theirs and before is not None and theirs[name] != before:
                final[name] = theirs[name]    # 일정앱에서 체크를 바꿨으면 그쪽이 이김
                pulled = pulled or theirs[name] != mine
            else:
                final[name] = mine
                pushed = pushed or theirs.get(name) != mine
        if view["title"] != snap["title"] or view["due"] != snap["due"] or set(theirs) != set(view["names"]):
            pushed = True
        if pushed or pulled or final != snap["names"]:
            entry = {"item": item, "view": {**view, "names": final}, "task": task, "pull": pulled, "push": pushed}
            (push if pushed else local).append(entry)
    summary = {"requestUp": len(new), "requestPush": len(push), "requestPull": sum(1 for e in (*push, *local) if e["pull"]),
               "requestEnd": len(finish) + len(delete)}
    if dry:
        return summary, errors
    writes = {}
    for item in new:
        view = request_view(item)
        try:
            created = ticktick("POST", "/task", token, request_body(view, project, token)) or {}
        except AppError as error:
            errors.append(str(error))
            continue
        writes[item["id"]] = (item, {**item, "rlink": {"p": project, "t": created["id"], "snap": view}})
    for entry in (*push, *local):
        item, view, task = entry["item"], entry["view"], entry["task"]
        if entry["push"]:
            try:
                ticktick("POST", f"/task/{task['id']}", token, request_body(view, item["rlink"]["p"], token, task))
            except AppError as error:
                errors.append(str(error))
                continue
        today = date.today().isoformat()
        targets = []
        for t in item["targets"]:
            t = dict(t)
            done = view["names"].get(t["name"], t["status"] in (2, 3))
            if done and t["status"] not in (2, 3):
                t.update(status=2, requestedAt=t["requestedAt"] or today, receivedAt=today)
            elif not done and t["status"] in (2, 3):
                t.update(status=1, requestedAt=t["requestedAt"] or today, receivedAt="")
            targets.append(t)
        writes[item["id"]] = (item, {**item, "targets": targets, "rlink": {**item["rlink"], "snap": request_view({**item, "targets": targets})}})
    for item, task in finish:
        try:
            ticktick("POST", f"/project/{item['rlink']['p']}/task/{task['id']}/complete", token)
        except AppError as error:
            errors.append(str(error))
            continue
        writes[item["id"]] = (item, {**item, "rlink": {"off": True}})
    for item, task in delete:
        try:
            ticktick("DELETE", f"/project/{item['rlink']['p']}/task/{task['id']}", token)
        except AppError as error:
            if error.status != 404:
                errors.append(str(error))
                continue
        writes[item["id"]] = (item, {**item, "rlink": {"off": True}})
    for item, _ in forget:
        writes[item["id"]] = (item, {**item, "rlink": {"off": True}})
    with LOCK, database() as db:
        with db:
            for item_id, (before, after) in writes.items():
                if read_item(db, "request", item_id) != before:
                    errors.append("맞추는 사이 바뀐 자료 요청은 다음에 맞춰요.")
                    continue
                write_item(db, "request", item_id, after)
    return summary, errors


def sync_request_setting(body):
    """자료 접수 현황 맞추기 켜기·끄기와 목록 이름. 끄면 이미 올린 항목은 일정앱에 그대로 남음."""
    config = load_config()
    name = clean_text(body.get("list"), 80)
    on = bool(body.get("on"))
    if on and not (config["sync_on"] and read_token()):
        raise AppError("먼저 일정앱을 연결해 주세요.")
    if on and not name:
        raise AppError("자료 접수 목록 이름을 적어 주세요.")
    if on:
        request_project(read_token(), {**config, "sync_request_list": name}, sync_projects(read_token(), config))
    config.update(sync_request_on=on, sync_request_list=name or config["sync_request_list"])
    save_config(config)
    return sync_status()


# ---------------------------------------------------------------- 현장 설치 (태그별)
FIELD_TEXTS = {"tag": 60, "eq": 120, "floor": 20, "batch": 20, "group": 60}
FIELD_DATES = ("deliver", "site", "done")   # 납품일 · 현장입고일 · 설치완료
FIELD_MAX = 3000


def equip_delivery(item):
    """납품일 = 장비 줄의 입고일(완료일이 있으면 그 날, 없으면 예정일)."""
    slot_ = item.get("si") or {}
    return real_date(slot_.get("actual")) or real_date(slot_.get("plan"))


def sync_fields(db, put):
    """장비 줄의 태그번호 칸 ↔ 현장 설치 줄. 장비 줄을 고칠 때마다 change() 안에서 함께 맞춤."""
    fields = [f for f in all_items(db, "fieldtag") if not f.get("deleted")]
    taken = {f["tag"] for f in fields if f["tag"] and f.get("src")}
    keep = set()
    for eq in all_items(db, "equip"):
        if eq.get("deleted"):
            continue
        tags = list(dict.fromkeys(expand_tags(eq.get("tags"))))
        derived = {"eq": eq["name"], "floor": eq["floor"], "batch": eq["batch"], "deliver": equip_delivery(eq), "src": eq["id"]}
        mine = {f["tag"]: f for f in fields if f.get("src") == eq["id"]}
        for tag in tags:
            item = mine.get(tag)
            if item is None:   # 직접 넣어 둔 같은 번호가 있으면 그 줄을 이어받음
                item = next((f for f in fields if f["tag"] == tag and not f.get("src")), None)
                if item is None and tag in taken:
                    continue
            if item is not None:
                keep.add(item["id"])
                new = {**item, **derived, "tag": tag}
                if new != item:
                    put("fieldtag", item["id"], new)
            else:
                new = new_field(db, tag=tag, **derived)
                put("fieldtag", new["id"], new)
                keep.add(new["id"])
                taken.add(tag)
    for f in fields:
        if f.get("src") and f["id"] not in keep:
            put("fieldtag", f["id"], {**f, "deleted": now_text()})


def live_fields(db):
    return [f for f in all_items(db, "fieldtag") if not f.get("deleted")]


def new_field(db, **values):
    return {"id": secrets.token_hex(6), "created": now_text(), "deleted": "", "order": next_order(db, "fieldtag"),
            "tag": "", "eq": "", "floor": "", "batch": "", "group": "", "deliver": "", "site": "", "done": "", **values}


def field_values(body):
    out = {}
    for key, limit in FIELD_TEXTS.items():
        if key in body:
            out[key] = clean_text(body[key], limit)
    for key in FIELD_DATES:
        if key in body:
            out[key] = clean_date(body[key])
    return out


def expand_tags(text):
    """줄바꿈·쉼표로 나눈 태그번호. P-101~105, P-101~P-105 처럼 이어지는 번호는 풀어서."""
    out = []
    for raw in re.split(r"[\n,;\t]+", str(text or "")):
        raw = raw.strip()
        if not raw:
            continue
        m = re.fullmatch(r"(.*?)(\d+)\s*~\s*(.*?)(\d+)", raw)
        if m and m.group(3) in ("", m.group(1)) and 0 <= int(m.group(4)) - int(m.group(2)) < 500:
            width = len(m.group(2))
            out += [m.group(1) + str(n).zfill(width) for n in range(int(m.group(2)), int(m.group(4)) + 1)]
        else:
            out.append(clean_text(raw, FIELD_TEXTS["tag"]))
    return out


def field_ids(body):
    ids = body.get("ids")
    if not isinstance(ids, list) or not ids or len(ids) > 5000:
        raise AppError("선택한 줄이 없어요.")
    return list(dict.fromkeys(str(i) for i in ids))


def save_field(body):
    """한 줄의 칸 저장. 묶음에 속한 줄의 현장입고일·설치완료는 같은 묶음 전체에 적용."""
    item_id, values = str(body.get("id") or ""), field_values(body.get("set") or {})
    if not item_id or not values:
        raise AppError("바꿀 내용이 없어요.")

    def edit(db, put):
        rows = live_fields(db)
        item = next((r for r in rows if r["id"] == item_id), None)
        if item is None:
            raise AppError("삭제됐거나 없는 줄이에요.")
        if item.get("src") and any(k in values for k in ("tag", "eq", "floor", "batch", "deliver")):
            raise AppError("이 줄은 [제작·납품]의 장비 줄에서 오는 값이에요. 그쪽 장비 줄에서 고쳐 주세요.")
        if values.get("tag") and any(r["tag"] == values["tag"] and r["id"] != item_id for r in rows):
            raise AppError(f"태그번호 {values['tag']}는 이미 있어요.")
        new = {**item, **values}
        if new["done"] and not new["site"]:
            new["site"] = new["done"]
        targets = [new]
        shared = {k: new[k] for k in ("site", "done") if k in values or (k == "site" and values.get("done"))}
        if new["group"] and shared:
            targets += [{**r, **shared} for r in rows if r["group"] == new["group"] and r["id"] != item_id]
        for row in targets:
            put("fieldtag", row["id"], row)

    return change("현장 설치 수정", edit) or {}


def add_fields(body):
    """태그 추가. 번호를 모르면 qty 만큼 '번호 미정' 줄을 만듦."""
    base = field_values({k: body.get(k, "") for k in ("eq", "floor", "batch", "deliver", "group")})
    tags = expand_tags(body.get("tags"))
    try:
        qty = int(body.get("qty") or 0)
    except (TypeError, ValueError):
        qty = 0
    if not tags and not 0 < qty <= 500:
        raise AppError("태그번호를 적거나 번호 미정 줄 개수(1~500)를 넣어 주세요.")

    def edit(db, put):
        rows = live_fields(db)
        if len(rows) + max(len(tags), qty) > FIELD_MAX:
            raise AppError(f"현장 설치 줄은 {FIELD_MAX}개까지 둘 수 있어요.")
        have = {r["tag"] for r in rows if r["tag"]}
        added = skipped = 0
        for tag in (tags or [""] * qty):
            if tag and tag in have:
                skipped += 1
                continue
            have.add(tag)
            put("fieldtag", (item := new_field(db, **base, tag=tag))["id"], item)
            added += 1
        if not added:
            raise AppError("이미 있는 태그번호예요.")
        return {"added": added, "skipped": skipped}

    return change("현장 설치 태그 추가", edit)


def paste_fields(body):
    rows = body.get("rows")
    if not isinstance(rows, list) or not rows or len(rows) > 3000:
        raise AppError("붙여넣은 줄이 없어요.")

    def edit(db, put):
        have = {r["tag"] for r in live_fields(db) if r["tag"]}
        total = len(live_fields(db))
        added = skipped = 0
        for row in rows:
            values = field_values(row if isinstance(row, dict) else {})
            tag = values.get("tag", "")
            if tag and tag in have:
                skipped += 1
                continue
            if total + added >= FIELD_MAX:
                raise AppError(f"현장 설치 줄은 {FIELD_MAX}개까지 둘 수 있어요.")
            have.add(tag)
            put("fieldtag", (item := new_field(db, **values))["id"], item)
            added += 1
        if not added:
            raise AppError("넣을 줄이 없어요. (이미 있는 번호만 있어요)")
        return {"added": added, "skipped": skipped}

    return change("현장 설치 붙여넣기", edit)


def group_fields(body):
    """name 이 있으면 선택한 줄을 한 묶음으로(기존 묶음에 속한 줄은 그 묶음 전체가 합쳐짐). 없으면 묶음에서 뺌."""
    ids, name = field_ids(body), clean_text(body.get("name"), FIELD_TEXTS["group"])

    def edit(db, put):
        rows = live_fields(db)
        chosen = [r for r in rows if r["id"] in ids]
        if not chosen:
            raise AppError("선택한 줄을 찾지 못했어요.")
        if not name:
            for r in chosen:
                if r["group"]:
                    put("fieldtag", r["id"], {**r, "group": ""})
            return {"count": len(chosen)}
        if len(chosen) < 2 and not any(r["group"] for r in chosen):
            raise AppError("묶을 줄을 2개 이상 선택해 주세요.")
        old = {r["group"] for r in chosen if r["group"]}
        for r in rows:
            if r["id"] in ids or (r["group"] and r["group"] in old):
                put("fieldtag", r["id"], {**r, "group": name})
        return {"count": len(chosen)}

    return change("현장 설치 묶기" if name else "현장 설치 묶음 풀기", edit)


def group_dates(body):
    """묶음 줄에서 현장입고일·설치완료를 한 번에 입력."""
    name = clean_text(body.get("name"), FIELD_TEXTS["group"])
    values = {k: clean_date(body[k]) for k in ("site", "done") if k in body}
    if not name or not values:
        raise AppError("바꿀 내용이 없어요.")
    if values.get("done") and "site" not in values:
        values["_fill"] = values["done"]

    def edit(db, put):
        rows = [r for r in live_fields(db) if r["group"] == name]
        if not rows:
            raise AppError("없는 묶음이에요.")
        for r in rows:
            new = {**r, **{k: v for k, v in values.items() if k != "_fill"}}
            if values.get("_fill") and not new["site"]:
                new["site"] = values["_fill"]
            put("fieldtag", r["id"], new)

    return change("현장 설치 묶음 날짜", edit) or {}


def fill_fields(body):
    """묶지 않은 줄의 현장입고일에 납품일을 한 번 복사."""
    ids = field_ids(body)

    def edit(db, put):
        count = skipped = 0
        for r in live_fields(db):
            if r["id"] not in ids:
                continue
            if r["group"] or not r["deliver"]:
                skipped += 1
                continue
            put("fieldtag", r["id"], {**r, "site": r["deliver"]})
            count += 1
        if not count:
            raise AppError("묶지 않은 줄 중에 납품일이 있는 줄을 선택해 주세요.")
        return {"count": count, "skipped": skipped}

    return change("현장입고일을 납품일로 채우기", edit)


def delete_fields(body):
    ids = field_ids(body)

    def edit(db, put):
        count = linked = 0
        for r in live_fields(db):
            if r["id"] in ids:
                if r.get("src"):
                    linked += 1
                    continue
                put("fieldtag", r["id"], {**r, "deleted": now_text()})
                count += 1
        if not count:
            raise AppError("[제작·납품]의 장비 줄에서 온 태그예요. 그쪽 장비 줄의 태그번호에서 지워 주세요." if linked else "이미 삭제된 줄이에요.")
        return {"count": count, "linked": linked}

    return change("현장 설치 삭제", edit)


# ---------------------------------------------------------------- JSON 백업
BACKUP_LIMIT = 200_000_000
BACKUP_NAMES = (("bigtask", "Task"), ("pjtlist", "프로젝트 목록"), ("todo", "할 일·일정"), ("note_", "회의록"), ("notetmpl", "회의 틀"), ("tasktmpl", "Task 틀"), ("alarm", "알림"), ("daylog", "업무일지"), ("diary", "예전 업무일지"), ("equip", "장비"), ("issue", "이슈"),
                ("safety", "안전품질"), ("request", "자료 요청"), ("fieldtag", "현장 설치"))


def backup_json(body):
    """저장한 내용 전체를 파일 하나로. 증빙 파일 자체와 PC마다 다른 설정(폴더 위치)은 넣지 않습니다."""
    with LOCK, database() as db:
        rows = [[kind, item_id, json.loads(data)] for kind, item_id, data in
                db.execute("SELECT kind,id,data FROM item ORDER BY kind,id")]
        stamps = {f"{kind}/{item_id}": at for kind, item_id, at in db.execute("SELECT kind,id,at FROM stamp")}
    text = json.dumps({"app": "work-dashboard", "type": "backup", "version": 1, "saved": now_text(), "items": rows, "stamps": stamps,
                       "hidden": [str(x) for x in load_config().get("hidden_events") or []]},
                      ensure_ascii=False, indent=1)
    return {"name": f"업무관리-백업-{datetime.now():%Y%m%d-%H%M}.json", "text": text}


def year_record(body):
    """한 해의 기록을 옵시디언용 md 여러 장(zip)으로: 차례, Task 마다 한 장, 회의마다 한 장, 달마다 한 장
    (완료한 할 일은 완료한 날, 일정은 날짜 기준으로 오늘까지, 업무일지). year 가 없으면 기록이 있는 연도만. 숨긴 일정은 뺌."""
    hidden, today = {str(x) for x in load_config().get("hidden_events") or []}, date.today().isoformat()
    with LOCK, database() as db:
        items, logs = all_items(db, "todo"), all_items(db, "daylog")
        big = [bt_view(t) for t in all_items(db, "bigtask") if not t.get("deleted")]
        meets, linked = [n for n in all_items(db, "note_") if not n.get("deleted")], bt_todos(db)
    met = lambda n: n.get("date") or n.get("received") or n["created"][:10]
    tasks = sorted((i for i in items if i["kind"] == "task" and i["done"]), key=lambda i: i["done"])
    # 반복 일정은 완료해서 남은 회차만 (앞으로의 회차는 기록이 아님)
    events = sorted((i for i in items if i["kind"] == "event" and str(i["id"]) not in hidden and i["date"]
                     and (i["done"] or (not i["repeat"] and i["date"] <= today))), key=lambda i: (i["date"], i["start"]))
    logs = sorted((x for x in logs if x["text"].strip()), key=lambda x: x["date"])
    dated = [(i["done"][:10], "task", i) for i in tasks] + [(i["date"], "event", i) for i in events] + [(x["date"], "log", x) for x in logs] \
        + [(met(n), "note", n) for n in sorted(meets, key=met)]
    # Task 는 등록한 해부터 보관한 해(진행 중이면 올해)까지
    spans = [(t["created"][:4], (t["done"] or today)[:4], t) for t in big]
    years = sorted({day[:4] for day, _, _ in dated} | {str(y) for a, b, _ in spans for y in range(int(a), int(b) + 1)}, reverse=True)
    year = str(body.get("year") or "")
    if not year:
        return {"years": years}
    if year not in years:
        raise AppError("그해의 기록이 없어요.")

    def named(day):
        return f"{day} ({'월화수목금토일'[date.fromisoformat(day).weekday()]})"

    def notes(item):
        text = "\n".join(t for t in (item["memo"].strip(), item.get("result", "").strip()) if t)
        return [f"  > {line}".rstrip() for line in text.splitlines()]

    def minutes(note):
        note = fold_note(note)
        facts = [NOTE_TYPES.get(note["type"], ""), f"참석 {note['attendees']}" if note["attendees"] else "", note["category"], note["status"]]
        lines = [f"# {note['title']}", "", " · ".join(f for f in (named(met(note)), *facts) if f), ""]
        lines += [note["body"].strip(), ""] if note["body"].strip() else []
        if note["actions"]:
            lines += ["## 액션", ""]
            for a in note["actions"]:
                about = " · ".join(v for v in (a.get("owner"), a.get("due") and f"기한 {a['due']}") if v)
                lines.append(f"- [{'x' if a.get('done') else ' '}] {a['text']}" + (f" ({about})" if about else ""))
            lines.append("")
        return lines + (["## 변경 이력", "", note["history"].strip()] if note.get("history", "").strip() else [])

    def whole_task(task):
        facts = [", ".join(task["pjts"]), task["due"] and f"기한 {task['due']}", f"등록 {task['created'][:10]}",
                 f"보관 {task['done'][:10]}" if task["done"] else "진행 중"]
        lines = [f"# {task['title']}", "", " · ".join(f for f in facts if f), ""]
        lines += ["## 개요", "", task["plan"].strip(), ""] if task["plan"].strip() else []
        todo = [r for r in linked if r["bt"] == task["id"]]
        if todo:
            lines += ["## 할 일", ""]
            for r in todo:
                state = f"완료 {r['done'][:10]}" if r["done"] else f"기한 {r['due']}" if r["due"] else ""
                lines.append(f"- [{'x' if r['done'] else ' '}] {r['title']}" + (f" ({state})" if state else ""))
                lines += [f"  > {line}".rstrip() for line in r["result"].strip().splitlines()]
            lines.append("")
        lines += ["## 진행 사항", "", task["progress"].strip(), ""] if task["progress"].strip() else []
        return lines + (["## 자료 링크", "", *[f"- {x['label']}: {x['path']}" for x in task["links"]], ""] if task["links"] else [])

    root, files, used = f"업무기록-{year}", {}, set()

    def page(folder, title):
        """겹치지 않는 파일 이름. 파일 이름과 옵시디언 링크에 못 쓰는 글자는 뺌."""
        name = re.sub(r"\s+", " ", re.sub(r'[\\/:*?"<>|#^\[\]\x00-\x1f]', " ", title)).strip(" .")[:80].strip(" .") or "제목 없음"
        path, n = f"{folder}/{name}", 2
        while path.lower() in used:
            path, n = f"{folder}/{name} ({n})", n + 1
        used.add(path.lower())
        return path

    def put(path, lines):
        files[path] = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip() + "\n"

    # 여러 해 폴더에 같은 이름의 Task 가 있어도 같은 해의 것으로 가도록 상대 위치로 링크
    link = lambda path, up="../": f"[[{up}{path}|{path.split('/')[-1]}]]"
    spanned = sorted((t for a, b, t in spans if a <= year <= b), key=lambda t: (bool(t["done"]), t["due"] or "9999", t["created"]))
    task_page = {t["id"]: page("Task", t["title"]) for t in spanned}
    names = {t["id"]: t["title"] for t in big}
    for t in spanned:
        put(task_page[t["id"]], whole_task(t))
    months, note_pages = [], []
    for month in range(1, 13):
        part = [(day, kind, item) for day, kind, item in dated if day.startswith(f"{year}-{month:02d}")]
        if not part:
            continue
        out = [f"# {year}년 {month}월"]
        for kind, head in (("task", "완료한 할 일"), ("event", "일정"), ("note", "회의록"), ("log", "업무일지")):
            rows = [(day, item) for day, k, item in part if k == kind]
            if rows:
                out += ["", f"## {head}", ""]
            for day, item in rows:
                if kind == "log":
                    out += [f"### {named(day)}", "", item["text"].strip(), ""]
                    continue
                if kind == "note":
                    path = page("회의록", f"{day} {item['title']}")
                    put(path, minutes(item)); note_pages.append(path)
                    out.append(f"- {link(path)}")
                    continue
                if kind == "task":
                    bt = item.get("bt")
                    more = f" · Task: {link(task_page[bt]) if bt in task_page else names[bt]}" if bt in names else ""
                else:
                    span = f" ~ {named(item['endDate'])}" if item["endDate"] > day else ""
                    clock = f" {item['start']}{'~' + item['end'] if item['end'] else ''}" if item["start"] else ""
                    more = f" · {item['place']}" if item["place"] else ""
                    day = named(day) + span + clock
                out += [f"- {named(day) if kind == 'task' else day} {item['title']}{more}", *notes(item)]
        path = page("월별", f"{year}-{month:02d}")
        put(path, out); months.append(path)
    first = [f"# {year}년 업무 기록", "", f"저장한 날: {named(today)}"]
    for head, paths in (("월별", months), ("Task", task_page.values()), ("회의록", note_pages)):
        if paths:
            first += ["", f"## {head}", "", *[f"- {link(path, './')}" for path in paths]]
    put(f"{year} 업무 기록", first)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, text in files.items():
            archive.writestr(f"{root}/{path}.md", text)
    return {"name": f"{root}.zip", "count": len(files), "data": base64.b64encode(buffer.getvalue()).decode("ascii")}


def backup_counts(rows):
    return {name: sum(1 for kind, _, data in rows if kind == wanted and not (isinstance(data, dict) and data.get("deleted")))
            for wanted, name in BACKUP_NAMES}


def restore_json(body):
    """백업 파일의 내용으로 바꿈. 먼저 지금 상태를 따로 저장하고, Ctrl+Z로도 되돌릴 수 있습니다."""
    try:
        data = json.loads(str(body.get("text") or "").lstrip("\ufeff"))
        if data.get("app") != "work-dashboard" or data.get("type") != "backup" or data.get("version") != 1:
            raise ValueError
        wanted = {}
        for kind, item_id, value in data["items"]:
            if not (isinstance(kind, str) and isinstance(item_id, str) and kind and isinstance(value, (dict, list))):
                raise ValueError
            wanted[(kind, item_id)] = value
    except (ValueError, TypeError, KeyError, AttributeError):
        raise AppError("이 대시보드에서 저장한 백업 파일이 아니에요.")
    with LOCK, database() as db:
        current = [[kind, item_id, json.loads(value)] for kind, item_id, value in db.execute("SELECT kind,id,data FROM item")]
        result = {"saved": str(data.get("saved", "")), "file": backup_counts([[k, i, v] for (k, i), v in wanted.items()]),
                  "now": backup_counts(current)}
        if not body.get("apply"):
            return result
        folder = DATA / "backup"
        folder.mkdir(parents=True, exist_ok=True)
        before = folder / f"before-restore-{datetime.now():%Y%m%d-%H%M%S}.db"
        with contextlib.closing(sqlite3.connect(before)) as copy:
            db.backup(copy)

    def edit(db, put):
        for kind, item_id in db.execute("SELECT kind,id FROM item").fetchall():
            if (kind, item_id) not in wanted:
                put(kind, item_id, None)
        for (kind, item_id), value in wanted.items():
            put(kind, item_id, value)

    change("JSON 백업 불러오기", edit)
    hidden = data.get("hidden")   # 숨긴 일정도 숨긴 채로. 예전 백업에는 없음
    if isinstance(hidden, list):
        config = load_config()
        have = [str(x) for x in config.get("hidden_events") or []]
        config["hidden_events"] = [*have, *(x for x in hidden if isinstance(x, str) and x not in have)][-2000:]
        save_config(config)
    return {**result, "before": str(before)}


# ---------------------------------------------------------------- 업무일지 (날짜마다 자유롭게 적는 한 칸)
def save_daylog(body):
    day = clean_date(body.get("date"))
    if not day:
        raise AppError("날짜를 골라 주세요.")
    text = clean_block(body.get("text"), 20000)

    def edit(db, put):
        put("daylog", day, {"id": day, "date": day, "text": text} if text.strip() else None)

    change("업무일지 저장" if text.strip() else "업무일지 삭제", edit)
    return {}


DAY_FORM = "[오늘 한 일]\n\n[특이사항]\n\n[내일 할 일]\n"
DAY_PULLS = ("task", "event", "bigtask")


def day_form(db):
    """업무일지 양식과, [한 일 가져오기]로 가져올 것."""
    item = read_item(db, "dayform", "main") or {}
    return {"text": item.get("text", DAY_FORM), "pull": [k for k in DAY_PULLS if k in item.get("pull", DAY_PULLS)]}


def save_day_form(body):
    text, wanted = clean_block(body.get("text"), 5000), body.get("pull")
    pull = [k for k in DAY_PULLS if isinstance(wanted, list) and k in wanted]
    change("업무일지 양식 저장", lambda db, put: put("dayform", "main", {"id": "main", "text": text, "pull": pull}))
    return {}


def day_work(body):
    """그날 완료한 할 일, 그날 일정, 그날 끝낸 Task를 한 줄씩. 숨긴 일정은 빼고, 저장은 하지 않음."""
    day = clean_date(body.get("date"))
    if not day:
        raise AppError("날짜를 골라 주세요.")
    hidden = {str(x) for x in load_config().get("hidden_events") or []}
    with LOCK, database() as db:
        pull = day_form(db)["pull"]
        items = all_items(db, "todo")
        big = [t for t in all_items(db, "bigtask") if not t.get("deleted")]
    names, lines = {t["id"]: t["title"] for t in big}, []
    if "event" in pull:
        seen = []
        for item in items:
            if item["kind"] != "event" or not item["date"] or str(item["id"]) in hidden:
                continue
            first, last = moved(item, date.fromisoformat(day))
            if first <= day <= last:
                seen.append((item["start"] if first == day else "", item["title"], item["place"]))
        lines += [f"- {start + ' ' if start else ''}{title}{f' ({place})' if place else ''}" for start, title, place in sorted(seen)]
    if "task" in pull:
        done = sorted((i for i in items if i["kind"] == "task" and i["done"][:10] == day), key=lambda i: i["done"])
        lines += [f"- {i['title']} 완료" + (f" ({names[i['bt']]})" if i.get("bt") in names else "") for i in done]
    if "bigtask" in pull:
        lines += [f"- Task 완료: {t['title']}" for t in big if str(t.get("done") or "")[:10] == day]
    return {"lines": list(dict.fromkeys(lines))}


# ---------------------------------------------------------------- PC↔태블릿 합치기
MERGE_KINDS = {"todo": "할 일·일정", "note_": "회의록", "bigtask": "Task", "diary": "업무일지", "request": "자료 요청", "pjtlist": "프로젝트 목록", "daylog": "업무일지", "notetmpl": "회의 틀", "tasktmpl": "Task 틀", "alarm": "알림", "dayform": "업무일지 양식"}


def merge_json(body):
    """다른 기기에서 저장한 파일을 지금 자료에 더함. 지금 자료는 지우지 않고, 같은 항목은 나중에 고친 쪽을 남김."""
    try:
        data = json.loads(str(body.get("text") or "").lstrip("\ufeff"))
        if data.get("app") != "work-dashboard" or data.get("type") != "backup" or data.get("version") != 1:
            raise ValueError
        rows = [(k, i, v) for k, i, v in data["items"]
                if k in MERGE_KINDS and isinstance(i, str) and isinstance(v, dict)]
        stamps = dict(data.get("stamps") or {})
    except (ValueError, TypeError, KeyError, AttributeError):
        raise AppError("PC나 태블릿에서 저장한 파일이 아니에요.")
    count = {"added": 0, "updated": 0}

    def edit(db, put):
        mine = {(k, i): at for k, i, at in db.execute("SELECT kind,id,at FROM stamp")}
        todos = all_items(db, "todo")
        linked = {t["link"]["t"]: t["id"] for t in todos if t.get("link")}
        removed = {t.get("t") for t in all_items(db, "syncdel")}
        for kind, item_id, value in rows:
            link = value.get("link") if kind == "todo" else None
            if link and read_item(db, kind, item_id) is None:
                if link.get("t") in removed:   # 여기서 지운 것은 되살리지 않음
                    continue
                item_id = linked.get(link.get("t"), item_id)   # 양쪽이 일정앱에서 따로 받은 같은 할 일
                value = {**value, "id": item_id}
            old = read_item(db, kind, item_id)
            newer = str(stamps.get(f"{kind}/{value.get('id', item_id)}", "")) > mine.get((kind, item_id), "")
            if old is None:
                if (kind, item_id) in mine and not newer:   # 여기서 나중에 지운 것
                    continue
                new = value
            elif kind == "pjtlist":
                new = {**old, "names": list(dict.fromkeys([*old.get("names", []), *value.get("names", [])]))}
            elif kind in ("notetmpl", "tasktmpl"):   # 양쪽에서 만든 틀을 모두 남김
                have = {t["id"] for t in old.get("items", [])} | {t["title"] for t in old.get("items", [])}
                new = {**old, "items": [*old.get("items", []),
                                        *(t for t in value.get("items", []) if t["id"] not in have and t["title"] not in have)]}
            elif kind == "alarm":   # 알림은 양쪽 것을 모두 남기고, 설정은 나중에 고친 쪽
                have = {x["id"] for x in old.get("items", [])} | {x["title"] for x in old.get("items", [])}
                new = {**(value if newer else old), "items": [*old.get("items", []),
                       *(x for x in value.get("items", []) if x["id"] not in have and x["title"] not in have)]}
            elif kind == "daylog":   # 같은 날 양쪽에서 적었으면 두 쪽 줄을 모두 남김
                mine_lines = old.get("text", "").split("\n")
                extra = [x for x in value.get("text", "").split("\n") if x.strip() and x not in mine_lines]
                new = {**old, "text": "\n".join([*mine_lines, *extra])[:20000]}
            elif kind == "todo":
                new = {**old, **value} if newer else dict(old)
                if old.get("link"):
                    new["link"] = old["link"]
                for key in ("bt", "result"):   # 일정앱으로는 오가지 않는 칸
                    if not new.get(key) and (old.get(key) or value.get(key)):
                        new[key] = old.get(key) or value.get(key)
            else:
                new = value if newer else old
            if new != old:
                count["added" if old is None else "updated"] += 1
                put(kind, item_id, new)

    with LOCK, database() as db:
        folder = DATA / "backup"
        folder.mkdir(parents=True, exist_ok=True)
        with contextlib.closing(sqlite3.connect(folder / f"before-merge-{datetime.now():%Y%m%d-%H%M%S}.db")) as copy:
            db.backup(copy)
    change("파일 합치기", edit)
    return count


POST_ROUTES = {
 "complete": complete, "task": add_task, "delete-task": delete_task, "reopen-todo": reopen_todo, "task-detail": task_detail, "edit-task": edit_task, "duplicate-task": duplicate_task,
    "settings": save_settings, "browser": browser_setup, "open": open_item, "completed": done_list, "done-all": done_all,
    "shortcut": save_shortcut, "delete": delete_item, "reorder": reorder, "group": save_group,
    "request": save_request, "request-action": request_action, "target": update_target,
    "bt-save": bt_save, "pjt-meta": pjt_meta, "tmpl-meta": tmpl_meta, "task-tmpl": task_tmpl, "alarm-meta": alarm_meta, "bt-action": bt_action,
    "undo": lambda body: step(False), "redo": lambda body: step(True),
    "field-save": save_field, "field-add": add_fields, "field-paste": paste_fields, "field-group": group_fields,
    "field-group-dates": group_dates, "field-fill": fill_fields, "field-delete": delete_fields,
    "equip-save": save_equip, "equip-batch": add_batch, "equip-paste": paste_equips, "equip-copy": copy_equip, "equip-delete": delete_equip, "equip-delete-many": delete_equips,
    "legacy-delete": delete_old_modules, "equip-note": equip_note,
    "equip-meta": equip_meta, "slab-save": save_slab, "task-pin": pin_task, "equip-import": import_equips, "equip-report": equip_report,
    "note-save": save_note, "note-paste": paste_note, "diary-save": save_diary, "diary-delete": delete_diary, "diary-meta": save_diary_meta, "diary-report": diary_report,
    "note-delete": delete_note, "note-next": next_note, "note-series": note_series, "note-state": note_state, "note-check": check_item, "note-box": check_line, "note-line": edit_line, "note-item": edit_item,
    "issue": save_issue, "issue-action": issue_action, "issue-meta": issue_meta, "issue-report": issue_report,
    "safety": save_safety, "safety-action": safety_action, "safety-report": safety_report, "loss-rates": save_loss_rates, "loss-report": loss_report,
    "evidence-remove": remove_evidence, "evidence-open": open_evidence, "evidence-pack": pack_evidence,
    "backup-json": backup_json, "year-record": year_record, "restore-json": restore_json, "merge-json": merge_json, "daylog-save": save_daylog, "dayform-save": save_day_form, "daylog-work": day_work,
    "sync": sync_now, "sync-connect": sync_connect, "sync-disconnect": sync_disconnect, "sync-request": sync_request_setting, "hide-event": hide_event,
    "quit": lambda body: {},
}


def log_error():
    try:
        DATA.mkdir(parents=True, exist_ok=True)
        with open(DATA / "dashboard.log", "a", encoding="utf-8") as file:
            file.write(f"--- {datetime.now():%Y-%m-%d %H:%M:%S}\n{traceback.format_exc()}\n")
    except OSError:
        pass


def problem_page(path, error):
    """화면 파일을 읽지 못할 때, 빈 오류 대신 이유를 보여 줍니다."""
    try:
        raw = path.read_bytes()
        detail = f"파일 크기: {len(raw):,}바이트\n파일 앞부분: {raw[:60]!r}"
        reason = "파일 내용이 바뀌었어요. 메일이나 회사 문서보안이 파일을 변환(암호화)했을 수 있어요."
    except OSError:
        detail = "폴더 안의 파일: " + ", ".join(sorted(p.name for p in path.parent.iterdir()))
        reason = "index.html 파일이 없거나 열 수 없어요. 파일 이름에 (1)이 붙지 않았는지 확인해 주세요."
    return ("<!doctype html><meta charset='utf-8'><title>대시보드 화면 파일 오류</title>"
            "<body style='font-family:Malgun Gothic,sans-serif;max-width:760px;margin:40px auto;line-height:1.7'>"
            "<h2>화면 파일(index.html)을 읽지 못했어요</h2>"
            f"<p>{reason}</p><p>압축파일 안의 index.html을 이 위치에 다시 풀어 덮어쓴 뒤 F5를 눌러 주세요.</p>"
            f"<pre style='white-space:pre-wrap;background:#eee;padding:12px'>위치: {html.escape(str(path))}\n"
            f"오류: {type(error).__name__}\n{html.escape(detail)}</pre>"
            f"<p>저장한 자료는 그대로예요: {html.escape(str(DATA))}</p>")


def page_source():
    """처음 읽은 화면을 계속 씁니다. 켜져 있는 동안 파일이 바뀌어도 프로그램과 화면이 어긋나지 않게."""
    path = BASE / "index.html"
    if path in PAGE_CACHE:
        return PAGE_CACHE[path]
    page = path.read_text(encoding="utf-8-sig")
    if "const PAGE_VERSION" in page:   # 온전한 화면만 기억: 깨진 파일은 고쳐서 새로고침하면 다시 읽음
        PAGE_CACHE[path] = page
    return page


FONT_FILES = ("Pretendard-Regular.woff2", "Pretendard-Bold.woff2")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # 창 없이 실행(pythonw)할 때를 위해 출력하지 않음
        pass

    def send(self, status, body, content_type="application/json; charset=utf-8"):
        if not isinstance(body, bytes):
            body = dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def local_host(self):
        return self.headers.get("Host") in (f"127.0.0.1:{PORT}", f"localhost:{PORT}")

    def do_GET(self):
        if not self.local_host():
            return self.send(403, {"error": "forbidden"})
        route = urllib.parse.urlsplit(self.path).path
        if route == "/":
            try:
                page = page_source().replace("__SESSION__", SESSION).replace("__VERSION__", VERSION)
            except (OSError, UnicodeError) as error:
                log_error()
                page = problem_page(BASE / "index.html", error)
            return self.send(200, page.encode("utf-8"), "text/html; charset=utf-8")
        if route.lstrip("/") in FONT_FILES:   # 프로그램 폴더에 같이 들어 있는 글꼴 (밖으로 접속하지 않음)
            try:
                return self.send(200, (BASE / route.lstrip("/")).read_bytes(), "font/woff2")
            except OSError:
                return self.send(404, {"error": "not found"})
        if route == "/ping":
            return self.send(200, {"app": "work-dashboard-ops", "version": VERSION, "pid": os.getpid(),
                                   "folder": str(BASE)})
        name = route[5:] if route.startswith("/api/") else ""
        if name in GET_ROUTES:
            return self.run_api(lambda: GET_ROUTES[name]())
        self.send(404, {"error": "not found"})

    def receive_evidence(self):
        """파일 내용을 그대로 받는 요청. 거절할 때도 나머지를 읽어야 화면에 이유가 전달됩니다."""
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query))
        try:
            length = max(0, int(self.headers.get("Content-Length", 0)))
        except ValueError:
            return self.send(400, {"error": "잘못된 요청이에요."})
        left = [length]

        class Body:
            def read(_, size):
                piece = self.rfile.read(min(size, left[0]))
                left[0] -= len(piece)
                return piece

        body = Body()

        def work():
            try:
                return add_evidence(query.get("kind"), query.get("id"), query.get("name"), length, body)
            finally:
                if length <= 4 * EVIDENCE_LIMIT:
                    while left[0] and body.read(1 << 20):
                        pass

        self.run_api(work)

    def do_POST(self):
        if self.local_host() and urllib.parse.urlsplit(self.path).path == "/api/evidence-upload":
            return self.receive_evidence()
        name = self.path[5:] if self.path.startswith("/api/") else ""
        if not self.local_host() or name not in POST_ROUTES:
            return self.send(403, {"error": "forbidden"})
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 <= length <= (IMPORT_LIMIT if name == "equip-import" else BACKUP_LIMIT if name in ("restore-json", "merge-json") else 262144):
                raise ValueError
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self.send(400, {"error": "잘못된 요청이에요."})
        if self.run_api(lambda: POST_ROUTES[name](body)) and name == "quit":
            threading.Thread(target=self.server.shutdown, daemon=True).start()

    def run_api(self, work):
        if not secrets.compare_digest(self.headers.get("X-Session", "").encode(), SESSION.encode()):
            self.send(403, {"error": "forbidden"})
            return False
        try:
            result = work()
            if isinstance(result, bytes):   # 증빙 묶음
                self.send(200, result, "application/zip")
            else:
                self.send(200, result or {})
            return True
        except AppError as error:
            self.send(400, {"error": str(error)})
        except Exception:
            log_error()
            self.send(500, {"error": f"처리 중 오류가 났어요. {DATA / 'dashboard.log'} 를 확인해 주세요."})
        return False


class Server(ThreadingHTTPServer):
    allow_reuse_address = False  # 두 번 실행되는 것을 막음
    daemon_threads = True


def local_open(url, data=None, headers=None):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 프록시를 거치지 않음
    return opener.open(urllib.request.Request(url, data=data, headers=headers or {}), timeout=3)


def already_running(url):
    """이미 켜진 대시보드의 정보. 대시보드가 아니면 None."""
    try:
        with local_open(url + "ping") as response:
            info = json.load(response)
        return info if info.get("app") == "work-dashboard-ops" else None
    except (OSError, ValueError, AttributeError):
        return None


def ask(text):
    return ctypes.windll.user32.MessageBoxW(None, text, "업무관리", 0x4 | 0x20 | 0x40000) == 6  # 예


def tell(text):
    ctypes.windll.user32.MessageBoxW(None, text, "업무관리", 0x10 | 0x40000)


def listener_pid():
    """대시보드 포트를 열고 있는 프로그램 번호."""
    result = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, timeout=15,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    for line in result.stdout.decode("ascii", "ignore").splitlines():
        parts = line.split()
        if len(parts) == 5 and parts[1] == f"127.0.0.1:{PORT}" and parts[3] == "LISTENING":
            return int(parts[4])
    return None


def stop_previous(url, info):
    """이전 대시보드를 끔: 먼저 정상 종료를 요청하고, 안 되면 그 프로그램만 강제로 종료."""
    try:
        with local_open(url) as response:
            session = re.search(r"const SESSION = '([^']+)'", response.read().decode("utf-8")).group(1)
        local_open(url + "api/quit", b"{}", {"X-Session": session, "Content-Type": "application/json"}).close()
        time.sleep(1)
    except Exception:  # 화면 파일이 깨진 이전 버전 등
        pass
    if already_running(url):
        pid = info.get("pid") or listener_pid()
        if pid and pid != os.getpid():
            os.kill(pid, 9)


def start_server(url, show):
    """서버를 만듭니다. 새로 켤 필요가 없으면 None."""
    try:
        return Server(("127.0.0.1", PORT), Handler)
    except OSError:
        info = already_running(url)
        if not info:
            tell(f"{PORT}번 포트를 다른 프로그램이 쓰고 있어 대시보드를 켜지 못했어요. PC를 다시 시작해 보세요.")
            return None
        same = info.get("version") == VERSION and info.get("folder") == str(BASE)
        if not same and ask("이전 대시보드 프로그램이 켜져 있어요.\n\n"
                            "이전 프로그램을 끄고 지금 버전을 실행할까요?\n(저장한 내용은 그대로예요.)"):
            try:
                stop_previous(url, info)
            except (OSError, subprocess.SubprocessError):
                log_error()
            for _ in range(20):
                try:
                    return Server(("127.0.0.1", PORT), Handler)
                except OSError:
                    time.sleep(0.3)
            tell("이전 프로그램을 끄지 못했어요. PC를 다시 시작한 뒤 실행해 주세요.")
            return None
        if show:
            open_dashboard(url)
        return None


def main():
    url = f"http://127.0.0.1:{PORT}/"
    show = "--no-browser" not in sys.argv
    server = start_server(url, show)
    if server is None:
        return
    try:
        try:
            migrate()
        except OSError:
            log_error()
            tell("이전에 저장한 내용을 옮기지 못했어요. 프로그램 폴더의 data 폴더를 지우지 말고 알려 주세요.")
            return
        with LOCK, database() as db:
            backup(db)
        startup_cleanup()
        try:
            page_source()
        except (OSError, UnicodeError):
            log_error()   # 화면을 열 때 이유를 보여 줌
        if show:
            threading.Timer(0.5, open_dashboard, [url]).start()
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        log_error()
        raise
