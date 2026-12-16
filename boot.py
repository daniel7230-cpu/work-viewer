"""PC 프로그램(app.py)을 태블릿 브라우저에서 그대로 쓰기 위한 바꿔 끼우기."""
import json
import os
import re
import sys
import types
import urllib.parse

from js import XMLHttpRequest
from pyodide.ffi import to_js

# 윈도우 전용 모듈은 빈 것으로
for name in ("winreg", "webbrowser"):
    sys.modules[name] = types.ModuleType(name)
os.environ["LOCALAPPDATA"] = "/data"

import app  # noqa: E402


def web_request(method, url, headers, data=None):
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.hostname != "api.ticktick.com":
        raise OSError("허용된 주소가 아님")
    request = XMLHttpRequest.new()
    request.open(method, url, False)   # 작업 스레드 안이라 기다려도 화면이 멈추지 않음
    for name, value in headers.items():
        if name.lower() != "user-agent":
            request.setRequestHeader(name, value)
    try:
        request.send(to_js(data) if data else None)
    except Exception:
        raise OSError("인터넷에 연결하지 못함")
    return request.status, str(request.responseText or "").encode("utf-8")


def read_token():
    path = app.DATA / "token.bin"
    return path.read_text(encoding="ascii") if path.exists() else None


def write_token(token):
    app.DATA.mkdir(parents=True, exist_ok=True)
    (app.DATA / "token.bin").write_text(token, encoding="ascii")


app.web_request = web_request
app.read_token = read_token
app.write_token = write_token
app.BACKUP_KEEP = 7
app.VERSION = re.search(r"const PAGE_VERSION = '(\w+)'", (app.BASE / "index.html").read_text(encoding="utf-8")).group(1)
app.build_id = lambda: app.VERSION


def pc_only(body):
    raise app.AppError("폴더·파일 열기는 PC에서만 할 수 있어요.")


app.POST_ROUTES["open"] = pc_only
app.POST_ROUTES["browser"] = lambda body: {"choice": "", "browsers": [], "samsung": "", "using": ""}

with app.LOCK, app.database() as db:
    app.backup(db)


def dispatch(method, route, query, body):
    """(상태 코드, JSON 글). PC 의 Handler 와 같은 규칙."""
    routes = app.GET_ROUTES if method == "GET" else app.POST_ROUTES
    if route not in routes:
        return 404, json.dumps({"error": "태블릿에서는 쓸 수 없는 기능이에요."}, ensure_ascii=False)
    try:
        result = routes[route]() if method == "GET" else routes[route](json.loads(body or "{}"))
        return 200, app.dumps(result or {})
    except app.AppError as error:
        return 400, app.dumps({"error": str(error)})
    except Exception:
        app.log_error()
        return 500, app.dumps({"error": "처리 중 오류가 났어요."})
