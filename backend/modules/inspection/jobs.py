"""任务由后台持有；页面只订阅自己的进度，断开连接不影响推理和历史落盘。"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
import json
import logging
import os
import sqlite3
import time
import uuid

from PIL import Image

from backend.common.images import decode_data_url
from backend.config.paths import RUNTIME_ROOT
from backend.modules.history.inspection_history import append_history, get_history_record
from backend.modules.history.report_revision import report_revision_state
from backend.modules.inspection.availability import ComponentError
from backend.modules.inspection.pipeline import get_agent
from backend.modules.inspection.utils import trim_output, strip_reasoning

DB = RUNTIME_ROOT / "jobs" / "inspection.sqlite"
pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="inspection")
logger = logging.getLogger(__name__)


@contextmanager
def database():
    DB.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    db = sqlite3.connect(DB, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        with db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, owner TEXT NOT NULL, token TEXT NOT NULL, digest TEXT NOT NULL,
                name TEXT, state TEXT NOT NULL, updated REAL, pid INTEGER, progress TEXT DEFAULT '[]',
                record TEXT, error TEXT, dismissed INTEGER DEFAULT 0, UNIQUE(owner, token))""")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS active_owner ON jobs(owner) WHERE state IN ('queued','running')")
            yield db
    finally:
        db.close()


def _cleanup(db):
    # 部署时进程异常退出，不能把旧任务一直显示为执行中，也不能静默重跑。
    for row in db.execute("SELECT id,pid FROM jobs WHERE state IN ('queued','running')").fetchall():
        try:
            os.kill(row["pid"], 0)
        except ProcessLookupError:
            _photo(row["id"]).unlink(missing_ok=True)
            db.execute("UPDATE jobs SET state='failed',error=?,updated=? WHERE id=? AND state IN ('queued','running')",
                       ("后台任务中断，请重新检测", time.time(), row["id"]))
    for row in db.execute("SELECT id FROM jobs WHERE state IN ('done','failed') AND updated<?",
                          (time.time() - 86400,)).fetchall():
        _photo(row["id"]).unlink(missing_ok=True)
        db.execute("DELETE FROM jobs WHERE id=?", (row["id"],))


def _photo(key):
    return DB.parent / (key + ".upload")


class QueueFull(Exception):
    pass


def submit(owner, data):
    image = data.get("image")
    token = data.get("requestId")
    if not isinstance(token, str) or not 8 <= len(token) <= 80:
        raise ValueError("请求编号无效")
    if not isinstance(image, str) or not image.startswith("data:image/") or len(image) > 32 * 1024 * 1024:
        raise ValueError("请上传有效图片（不超过 24 MB）")
    content, mime = decode_data_url(image)
    if not content or mime not in {"image/png", "image/jpeg", "image/webp"}:
        raise ValueError("不支持该图片格式")
    try:
        with Image.open(BytesIO(content)) as picture:
            if Image.MIME.get(picture.format) != mime or not image.isascii() or picture.width * picture.height > 48_000_000:
                raise ValueError("图片格式或尺寸不支持")
            picture.verify()
    except (Image.DecompressionBombError, OSError, SyntaxError) as exc:
        raise ValueError("图片已损坏或格式不支持") from exc
    digest = sha256(content).hexdigest()
    key = uuid.uuid4().hex
    name = str(data.get("imageName") or "现场图片")[:160]
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        _cleanup(db)
        old = db.execute("""SELECT id,digest FROM jobs WHERE owner=? AND
                          (token=? OR state IN ('running','queued')) ORDER BY updated DESC LIMIT 1""",
                         (owner, token)).fetchone()
        if old:
            if old["digest"] != digest:
                raise BlockingIOError("已有检测任务正在执行")
            return old["id"]
        if db.execute("SELECT COUNT(*) FROM jobs WHERE state IN ('running','queued')").fetchone()[0] >= 10:
            raise QueueFull("队列已满，请稍后重试")
        db.execute("UPDATE jobs SET dismissed=1 WHERE owner=?", (owner,))
        db.execute("""INSERT INTO jobs(id,owner,token,digest,name,state,updated,pid)
                      VALUES (?,?,?,?,?,'queued',?,?)""", (key, owner, token, digest, name, time.time(), os.getpid()))
        with _photo(key).open("x", encoding="ascii") as file:
            file.write(image)
    pool.submit(_run, key)
    return key


def _run(key):
    events = []

    def progress(event):
        events.append(event)
        with database() as db:
            db.execute("UPDATE jobs SET progress=?,updated=? WHERE id=?",
                       (json.dumps(events[-40:], ensure_ascii=False), time.time(), key))

    try:
        with database() as db:
            if not db.execute("UPDATE jobs SET state='running',updated=? WHERE id=? AND state='queued'",
                              (time.time(), key)).rowcount:
                return
        data = dict(image=_photo(key).read_text("ascii"), query="请帮我判断这张图片里面的消防栓存在的异常")
        agent = get_agent()
        state = agent.stream_checked(data, progress_callback=progress)
        report = trim_output(strip_reasoning(state["report"]), max_chars=max(agent.settings.max_output_chars, 4000))
        if not report:
            raise RuntimeError("empty report")
        record = append_history(data, report, state.get("usage", {}), finish_reason="judge_checked",
                                task=state.get("task", "auto"), yolo=state.get("yolo", {}), trace=state.get("trace", {}))
        with database() as db:
            db.execute("UPDATE jobs SET state='done',record=?,updated=? WHERE id=?", (record["id"], time.time(), key))
    except Exception as exc:
        logger.error("检测任务失败 %s: %s", key, type(exc).__name__)
        message = str(exc) if isinstance(exc, ComponentError) else "检测任务失败，请重试"
        with database() as db:
            db.execute("UPDATE jobs SET state='failed',error=?,updated=? WHERE id=?", (message, time.time(), key))
    finally:
        _photo(key).unlink(missing_ok=True)


def lookup(owner, key=None, *, preview=False):
    with database() as db:
        _cleanup(db)
        if key:
            row = db.execute("SELECT * FROM jobs WHERE owner=? AND id=?", (owner, key)).fetchone()
        else:
            row = db.execute("SELECT * FROM jobs WHERE owner=? AND dismissed=0 ORDER BY updated DESC LIMIT 1",
                             (owner,)).fetchone()
    if not row:
        return None
    result = dict(id=row["id"], imageName=row["name"], status=row["state"], error=row["error"],
                  progress=json.loads(row["progress"]))
    if row["state"] == "done":
        try:
            record = get_history_record(row["record"])
        except KeyError:
            return None  # 用户已删除历史，不从副本恢复。
        result["history"] = {**record, **report_revision_state(record)}
    elif preview and row["state"] in ("queued", "running"):
        try:
            result["image"] = _photo(row["id"]).read_text("ascii")
        except FileNotFoundError:
            pass  # 恰好写完历史，下次轮询会拿到记录。
    return result


def dismiss(owner, key):
    with database() as db:
        db.execute("UPDATE jobs SET dismissed=1 WHERE owner=? AND id=? AND state IN ('failed','done')", (owner, key))
