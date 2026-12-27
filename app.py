# -*- coding: utf-8 -*-
"""Prompt 图书馆 · Prompt & Skill 馆藏服务

本地优先的提示词与技能文件管理工具：
- FastAPI 提供 API 与静态页面
- SQLite 保存馆藏元数据与正文
- 每本书同步一份带 frontmatter 的 Markdown 到 vault/，可被任何编辑器或 Git 接管
- 支持从本机目录扫描 SKILL.md / *.prompt.md / prompts / skills 目录下的 Markdown
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import queue
import re
import shutil
import sqlite3
import sys
import threading
import time
import urllib.parse
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import requests
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel


# ---------------------------------------------------------------------------
# 路径与常量
# ---------------------------------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
DATA_DIR = Path(os.environ.get("FOLIO_DATA_DIR", str(BASE_DIR / "data"))).resolve()
DB_PATH = Path(os.environ.get("FOLIO_DB_PATH", str(DATA_DIR / "library.db"))).resolve()
VAULT_DIR = Path(os.environ.get("FOLIO_VAULT_DIR", str(DATA_DIR / "vault"))).resolve()
TRASH_DIR = VAULT_DIR / ".trash"
PORT = int(os.environ.get("FOLIO_PORT", "8320"))

DEFAULT_SHELF = "未分类"
IMPORT_SHELF = "导入书架"
MAX_FILE_BYTES = 600 * 1024
MAX_TOTAL_UPLOAD_BYTES = 8 * 1024 * 1024
MAX_UPLOAD_FILES = 300
MAX_SCAN_CANDIDATES = 500
MAX_SCAN_DEPTH = 8

# 大模型接入（LLM）：默认读取本机环境变量；用户在「LLM 接入」里保存的配置优先。
# 下面的 ENV_* 只是默认值，运行时一律通过 effective_llm_config() 取当前生效配置。
ENV_TRANSLATE_API_KEY = (
    os.environ.get("FOLIO_TRANSLATE_API_KEY")
    or os.environ.get("DEEPSEEK_API_KEY")
    or os.environ.get("DEEPSEEK-API-KEY")
    or ""
).strip()
ENV_TRANSLATE_BASE_URL = (
    os.environ.get("FOLIO_TRANSLATE_BASE_URL")
    or os.environ.get("DEEPSEEK_BASE_URL")
    or "https://api.deepseek.com"
).rstrip("/")
ENV_TRANSLATE_MODEL = (os.environ.get("FOLIO_TRANSLATE_MODEL") or "deepseek-chat").strip() or "deepseek-chat"
LLM_DEFAULT_BASE_URL = "https://api.deepseek.com"
LLM_DEFAULT_MODEL = "deepseek-chat"
LLM_SETTINGS_KEY = "llm"
AUTO_TRANSLATE = os.environ.get("FOLIO_AUTO_TRANSLATE", "1").strip().lower() not in ("0", "false", "off", "no")
TRANSLATE_MAX_CHUNK = 6000

ALLOWED_UPLOAD_EXT = (".md", ".markdown", ".txt", ".prompt")
SCAN_SKIP_DIRS = {
    ".git", ".svn", ".hg", "node_modules", "__pycache__", ".venv", "venv",
    "env", "dist", "build", "target", ".idea", ".vscode", ".next", ".nuxt",
    "site-packages", "vendor", "coverage", ".pytest_cache", ".mypy_cache",
}
logging.basicConfig(level=logging.INFO, format="%(asctime)s [folio] %(message)s")
log = logging.getLogger("folio")

WRITE_LOCK = threading.RLock()

# ---------------------------------------------------------------------------
# 数据库
# ---------------------------------------------------------------------------


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def count_chars(text: str) -> int:
    return len(re.sub(r"\s+", "", text or ""))


def get_conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    VAULT_DIR.mkdir(parents=True, exist_ok=True)
    TRASH_DIR.mkdir(parents=True, exist_ok=True)
    conn = get_conn()
    try:
        # journal_mode 是持久化设置，只在初始化时切一次 WAL；不要每条连接都执行，
        # 否则后台翻译线程与读取并发时，Windows 上偶尔会报 "attempt to write a readonly database"。
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS books (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                catalog_no TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                type TEXT NOT NULL CHECK (type IN ('prompt', 'skill')),
                shelf TEXT NOT NULL DEFAULT '未分类',
                summary TEXT NOT NULL DEFAULT '',
                content TEXT NOT NULL DEFAULT '',
                tags TEXT NOT NULL DEFAULT '[]',
                source TEXT NOT NULL DEFAULT 'manual',
                source_path TEXT,
                source_hash TEXT,
                vault_file TEXT NOT NULL DEFAULT '',
                favorite INTEGER NOT NULL DEFAULT 0,
                read_count INTEGER NOT NULL DEFAULT 0,
                word_count INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                opened_at TEXT,
                zh_content TEXT NOT NULL DEFAULT '',
                zh_status TEXT NOT NULL DEFAULT 'none',
                zh_hash TEXT NOT NULL DEFAULT '',
                zh_error TEXT NOT NULL DEFAULT '',
                zh_model TEXT NOT NULL DEFAULT '',
                zh_updated_at TEXT
            );
            CREATE UNIQUE INDEX IF NOT EXISTS idx_books_source_path
                ON books(source_path) WHERE source_path IS NOT NULL;
            CREATE INDEX IF NOT EXISTS idx_books_shelf ON books(shelf);
            CREATE INDEX IF NOT EXISTS idx_books_type ON books(type);
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            );
            """
        )
        # 兼容旧数据库：补齐自动翻译所需的列
        existing_cols = {row["name"] for row in conn.execute("PRAGMA table_info(books)").fetchall()}
        for col_name, col_ddl in (
            ("zh_content", "TEXT NOT NULL DEFAULT ''"),
            ("zh_status", "TEXT NOT NULL DEFAULT 'none'"),
            ("zh_hash", "TEXT NOT NULL DEFAULT ''"),
            ("zh_error", "TEXT NOT NULL DEFAULT ''"),
            ("zh_model", "TEXT NOT NULL DEFAULT ''"),
            ("zh_updated_at", "TEXT"),
        ):
            if col_name not in existing_cols:
                conn.execute(f"ALTER TABLE books ADD COLUMN {col_name} {col_ddl}")
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Frontmatter（YAML 子集）解析与生成
# ---------------------------------------------------------------------------


def _strip_quotes(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        inner = value[1:-1]
        if value[0] == '"':
            try:
                return json.loads(value)
            except Exception:
                return inner.replace('\\"', '"').replace("\\n", "\n")
        return inner.replace("''", "'")
    return value


def _parse_inline_list(value: str) -> list[str]:
    inner = value.strip()[1:-1]
    return [item for item in (_strip_quotes(x) for x in inner.split(",")) if item]


def parse_yaml_subset(lines: list[str]) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    current_key: str | None = None
    for raw in lines:
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        stripped = raw.strip()
        if stripped.startswith("- ") and current_key:
            val = _strip_quotes(stripped[2:])
            if meta.get(current_key) is None:
                meta[current_key] = []
            if isinstance(meta[current_key], list) and val:
                meta[current_key].append(val)
            continue
        match = re.match(r"^([A-Za-z_][\w\-]*)\s*:\s*(.*)$", raw)
        if not match:
            continue
        key = match.group(1).strip().lower()
        value = match.group(2).strip()
        current_key = key
        if value == "":
            meta[key] = None
        elif value.startswith("[") and value.endswith("]"):
            meta[key] = _parse_inline_list(value)
        else:
            meta[key] = _strip_quotes(value)
    return meta


def split_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    if text is None:
        return {}, ""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if text.startswith("\ufeff"):
        text = text[1:]
    lines = text.split("\n")
    if lines and lines[0].strip() == "---":
        for idx in range(1, min(len(lines), 80)):
            if lines[idx].strip() in ("---", "..."):
                meta = parse_yaml_subset(lines[1:idx])
                body = "\n".join(lines[idx + 1:]).strip("\n")
                return meta, body
    return {}, text.strip("\n")


def normalize_tags(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        raw = re.split(r"[,，;；]", value)
    elif isinstance(value, (list, tuple, set)):
        raw = []
        for item in value:
            raw.extend(re.split(r"[,，;；]", str(item)))
    else:
        raw = [str(value)]
    tags: list[str] = []
    seen: set[str] = set()
    for item in raw:
        tag = _strip_quotes(str(item)).strip().lstrip("#").strip()
        tag = re.sub(r"\s+", " ", tag)[:24]
        if tag and tag.lower() not in seen:
            seen.add(tag.lower())
            tags.append(tag)
        if len(tags) >= 20:
            break
    return tags


def yaml_scalar(value: Any) -> str:
    """生成合法的 YAML 标量：字符串统一用 JSON 双引号，列表用 flow 形式。"""
    return json.dumps(value, ensure_ascii=False)


def build_markdown(book: dict[str, Any]) -> str:
    lines = ["---"]
    lines.append(f"title: {yaml_scalar(book['title'])}")
    lines.append(f"type: {book['type']}")
    lines.append(f"shelf: {yaml_scalar(book['shelf'])}")
    lines.append(f"summary: {yaml_scalar(book.get('summary') or '')}")
    lines.append(f"tags: {json.dumps(book.get('tags') or [], ensure_ascii=False)}")
    lines.append(f"catalog_no: {book['catalog_no']}")
    lines.append(f"favorite: {'true' if book.get('favorite') else 'false'}")
    lines.append(f"source: {book.get('source', 'manual')}")
    if book.get("source_path"):
        lines.append(f"source_path: {yaml_scalar(book['source_path'])}")
    lines.append(f"created_at: {yaml_scalar(book.get('created_at', ''))}")
    lines.append(f"updated_at: {yaml_scalar(book.get('updated_at', ''))}")
    lines.append("---")
    lines.append("")
    body = (book.get("content") or "").lstrip("\n")
    if not re.match(r"^#\s+\S", body):
        body = f"# {book['title']}\n\n{body}"
    return "\n".join(lines) + "\n\n" + body.rstrip() + "\n"


# ---------------------------------------------------------------------------
# Vault 同步（每本书一份 Markdown，便于 Git / 外部编辑器接管）
# ---------------------------------------------------------------------------

_INVALID_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def slugify(title: str) -> str:
    slug = _INVALID_FILENAME.sub("", title or "").strip().rstrip(".")
    slug = re.sub(r"\s+", "-", slug)
    slug = re.sub(r"-{2,}", "-", slug)
    return slug[:28].strip("-") or "untitled"


def vault_filename(catalog_no: str, title: str) -> str:
    return f"{catalog_no}-{slugify(title)}.md"


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def _trash_file(filename: str) -> None:
    if not filename:
        return
    src = VAULT_DIR / filename
    if not src.exists():
        return
    TRASH_DIR.mkdir(parents=True, exist_ok=True)
    dst = TRASH_DIR / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}__{filename}"
    counter = 1
    while dst.exists():
        dst = TRASH_DIR / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}__{counter}__{filename}"
        counter += 1
    try:
        shutil.move(str(src), str(dst))
    except Exception as exc:  # pragma: no cover - 仅文件系统异常时触发
        log.warning("移入回收站失败 %s: %s", filename, exc)


def sync_vault(old: dict[str, Any] | None, new: dict[str, Any]) -> str:
    """把馆藏写成 Markdown 文件；旧文件名不同则把旧副本移入 .trash。返回新文件名。"""
    filename = vault_filename(new["catalog_no"], new["title"])
    try:
        _atomic_write(VAULT_DIR / filename, build_markdown(new))
    except Exception as exc:  # pragma: no cover
        log.warning("写入 vault 失败 %s: %s", filename, exc)
        return old.get("vault_file", "") if old else ""
    old_file = (old or {}).get("vault_file") or ""
    if old_file and old_file != filename:
        _trash_file(old_file)
    return filename


# ---------------------------------------------------------------------------
# 导入推断
# ---------------------------------------------------------------------------


def decode_bytes(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _clean_dir_name(name: str) -> str:
    name = re.sub(r"__skillhub$", "", name.strip(), flags=re.I)
    return name.strip() or "未命名"


def _first_h1(body: str) -> str:
    match = re.search(r"^#\s+(.+?)\s*#*\s*$", body, re.M)
    if not match:
        return ""
    return re.sub(r"[`*_]", "", match.group(1)).strip()


def _first_paragraph(body: str) -> str:
    in_fence = False
    for raw in body.split("\n"):
        line = raw.strip()
        if line.startswith("```") or line.startswith("~~~"):
            in_fence = not in_fence
            continue
        if in_fence or not line:
            continue
        if line.startswith(("#", "|", ">", "---", "***", "___")):
            continue
        if re.match(r"^([-*+]|\d+[.)])\s+", line):
            continue
        text = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", line)
        text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
        text = re.sub(r"[`*_~]", "", text)
        text = re.sub(r"\s+", " ", text).strip()
        if text:
            return text[:132] + ("…" if len(text) > 132 else "")
    return ""


def infer_type_from_path(path_str: str) -> Literal["prompt", "skill"] | None:
    p = Path(path_str.replace("\\", "/"))
    name = p.name.lower()
    dir_parts = [part.lower() for part in p.parts[:-1]]
    if name == "skill.md":
        return "skill"
    if name.endswith((".prompt.md", ".prompt")):
        return "prompt"
    if any(part in ("prompts", "prompt") for part in dir_parts):
        return "prompt"
    if any(part in ("skills", "skill") for part in dir_parts):
        return "skill"
    return None


def infer_book(path_str: str, raw_text: str, shelf_override: str | None = None) -> dict[str, Any] | None:
    """根据路径、frontmatter 与正文推断一本书的元数据。无法识别时返回 None。"""
    meta, body = split_frontmatter(raw_text)
    cleaned = body.strip()
    if not cleaned:
        return None

    p = Path(path_str.replace("\\", "/"))
    filename = p.name
    filename_lower = filename.lower()
    inferred = infer_type_from_path(path_str)
    meta_type = str(meta.get("type") or "").strip().lower()
    if inferred:
        btype: Literal["prompt", "skill"] = inferred
    elif meta_type in ("prompt", "skill"):
        btype = meta_type  # type: ignore[assignment]
    else:
        btype = "prompt"

    h1 = _first_h1(cleaned)
    if filename_lower == "skill.md" and p.parent.name:
        fallback_title = _clean_dir_name(p.parent.name)
    else:
        fallback_title = re.sub(
            r"\.(prompt\.md|prompt|markdown|md|txt)$", "", filename, flags=re.I
        ).strip() or "未命名"

    title_candidates = [
        meta.get("title"), h1, meta.get("name"), fallback_title,
    ]
    title = ""
    for cand in title_candidates:
        if isinstance(cand, str) and cand.strip():
            title = re.sub(r"\s+", " ", cand).strip()
            break
    title = title[:120]

    summary = ""
    for key in ("description", "summary"):
        val = meta.get(key)
        if isinstance(val, str) and val.strip():
            summary = re.sub(r"\s+", " ", val).strip()
            break
    if not summary:
        summary = _first_paragraph(cleaned)
    summary = summary[:280] + ("…" if len(summary) > 280 else "")

    tags = normalize_tags(meta.get("tags") or meta.get("keywords"))
    shelf = (shelf_override or "").strip()
    if not shelf:
        for key in ("shelf", "project"):
            val = meta.get(key)
            if isinstance(val, str) and val.strip():
                shelf = val.strip()
                break
    shelf = (shelf or IMPORT_SHELF)[:40]

    return {
        "type": btype,
        "title": title,
        "shelf": shelf,
        "summary": summary,
        "tags": tags,
        "content": cleaned,
    }


def classify_scan_file(path: Path) -> Literal["prompt", "skill"] | None:
    """扫描目录时只收「明确是 Prompt / Skill」的文件，避免把 README、参考资料一并收进来。"""
    name = path.name.lower()
    if name == "skill.md":
        return "skill"
    if name.endswith((".prompt.md", ".prompt")):
        return "prompt"
    if not name.endswith((".md", ".markdown")):
        return None
    parts = [part.lower() for part in path.parts[:-1]]
    if any(part in ("prompts", "prompt") for part in parts):
        return "prompt"
    # skills/ 目录下只收顶层 Markdown（例如 skills/foo.md）；子目录里的 README、参考资料一律忽略
    if parts and parts[-1] in ("skills", "skill"):
        return "skill"
    return None


# ---------------------------------------------------------------------------
# 序列化与校验
# ---------------------------------------------------------------------------


def row_to_book(row: sqlite3.Row, with_content: bool = False) -> dict[str, Any]:
    try:
        tags = json.loads(row["tags"] or "[]")
    except Exception:
        tags = []
    data: dict[str, Any] = {
        "id": row["id"],
        "catalog_no": row["catalog_no"],
        "title": row["title"],
        "type": row["type"],
        "shelf": row["shelf"],
        "summary": row["summary"],
        "tags": tags,
        "favorite": bool(row["favorite"]),
        "source": row["source"],
        "source_path": row["source_path"],
        "vault_file": row["vault_file"],
        "read_count": row["read_count"],
        "word_count": row["word_count"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "opened_at": row["opened_at"],
        "zh_status": row["zh_status"] or "none",
    }
    if with_content:
        data["content"] = row["content"]
        data["translatable"] = is_english_content(row["content"])
        data["zh_content"] = row["zh_content"] if data["zh_status"] == "done" else ""
        data["zh_error"] = row["zh_error"] if data["zh_status"] == "failed" else ""
        data["zh_model"] = row["zh_model"] or ""
        data["zh_updated_at"] = row["zh_updated_at"]
    return data


def validate_book_payload(payload: "BookPayload") -> dict[str, Any]:
    title = re.sub(r"\s+", " ", (payload.title or "").replace("\n", " ")).strip()
    if not title:
        raise HTTPException(status_code=422, detail="书名不能为空")
    if len(title) > 120:
        raise HTTPException(status_code=422, detail="书名请控制在 120 字以内")
    if payload.type not in ("prompt", "skill"):
        raise HTTPException(status_code=422, detail="类型只能是提示词或技能")
    shelf = re.sub(r"\s+", " ", (payload.shelf or "").replace("\n", " ")).strip() or DEFAULT_SHELF
    if len(shelf) > 40:
        raise HTTPException(status_code=422, detail="书架名称请控制在 40 字以内")
    summary = re.sub(r"[ \t]+", " ", (payload.summary or "").strip())
    if len(summary) > 400:
        raise HTTPException(status_code=422, detail="简介请控制在 400 字以内")
    content = (payload.content or "").replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    if not content.strip():
        raise HTTPException(status_code=422, detail="正文不能为空，至少写一句可复用的指令或步骤")
    if len(content) > 600_000:
        raise HTTPException(status_code=422, detail="正文超过 60 万字符，请拆分为多本书")
    tags = normalize_tags(payload.tags)
    return {
        "title": title,
        "type": payload.type,
        "shelf": shelf,
        "summary": summary,
        "tags": tags,
        "content": content,
        "word_count": count_chars(content),
    }


# ---------------------------------------------------------------------------
# 馆藏读写核心
# ---------------------------------------------------------------------------


def next_catalog_no(conn: sqlite3.Connection) -> str:
    rows = conn.execute("SELECT catalog_no FROM books").fetchall()
    max_no = 0
    for row in rows:
        match = re.match(r"^F-(\d+)$", row["catalog_no"] or "")
        if match:
            max_no = max(max_no, int(match.group(1)))
    return f"F-{max_no + 1:04d}"


def upsert_import(
    conn: sqlite3.Connection, source_path: str, raw_text: str, shelf_override: str | None
) -> tuple[str, dict[str, Any] | None]:
    """返回 (added|updated|unchanged|skipped, book)。调用方需持有 WRITE_LOCK。"""
    inferred = infer_book(source_path, raw_text, shelf_override)
    if inferred is None:
        return "skipped", None
    content_hash = hashlib.sha256(raw_text.encode("utf-8", errors="replace")).hexdigest()
    existing = conn.execute(
        "SELECT * FROM books WHERE source_path = ?", (source_path,)
    ).fetchone()
    now = now_iso()
    if existing:
        if existing["source_hash"] == content_hash:
            return "unchanged", row_to_book(existing, with_content=False)
        new_data = dict(row_to_book(existing, with_content=False))
        new_data.update({
            "title": inferred["title"], "summary": inferred["summary"],
            "tags": inferred["tags"], "content": inferred["content"],
            "word_count": count_chars(inferred["content"]), "updated_at": now,
            "vault_file": existing["vault_file"],
            "created_at": existing["created_at"], "favorite": bool(existing["favorite"]),
            "source": existing["source"], "source_path": existing["source_path"],
            "catalog_no": existing["catalog_no"], "type": existing["type"],
            "shelf": existing["shelf"],
        })
        new_file = sync_vault(dict(existing), new_data)
        conn.execute(
            """
            UPDATE books SET title=?, summary=?, content=?, tags=?, source_hash=?,
                             word_count=?, updated_at=?, vault_file=?
            WHERE id=?
            """,
            (
                new_data["title"], new_data["summary"], new_data["content"],
                json.dumps(new_data["tags"], ensure_ascii=False), content_hash,
                new_data["word_count"], now, new_file, existing["id"],
            ),
        )
        should_enqueue = _apply_translation_after_write(conn, existing["id"], existing, inferred["content"])
        conn.commit()
        if should_enqueue:
            enqueue_translation(existing["id"], content_digest(inferred["content"]))
        fresh = conn.execute("SELECT * FROM books WHERE id = ?", (existing["id"],)).fetchone()
        updated_book = row_to_book(fresh, with_content=False)
        updated_book["vault_file"] = new_file
        return "updated", updated_book

    catalog_no = next_catalog_no(conn)
    filename = vault_filename(catalog_no, inferred["title"])
    cur = conn.execute(
        """
        INSERT INTO books (catalog_no, title, type, shelf, summary, content, tags,
                           source, source_path, source_hash, vault_file, favorite,
                           read_count, word_count, created_at, updated_at, opened_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, 'file', ?, ?, ?, 0, 0, ?, ?, ?, NULL)
        """,
        (
            catalog_no, inferred["title"], inferred["type"], inferred["shelf"],
            inferred["summary"], inferred["content"],
            json.dumps(inferred["tags"], ensure_ascii=False), source_path,
            content_hash, filename, count_chars(inferred["content"]), now, now,
        ),
    )
    book_id = cur.lastrowid
    should_enqueue = _apply_translation_after_write(conn, book_id, None, inferred["content"])
    conn.commit()
    if should_enqueue:
        enqueue_translation(book_id, content_digest(inferred["content"]))
    fresh = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
    book = row_to_book(fresh, with_content=True)
    new_file = sync_vault(None, book)
    if new_file != filename:
        conn.execute("UPDATE books SET vault_file=? WHERE id=?", (new_file, book_id))
        conn.commit()
        book["vault_file"] = new_file
    return "added", book


def _safe_rel_path(path_str: str, fallback_name: str = "") -> str:
    raw = (path_str or fallback_name or "未命名.md").replace("\\", "/")
    parts = []
    for part in raw.split("/"):
        part = part.strip()
        if not part or part in (".", ".."):
            continue
        part = re.sub(r'[<>:"|?*\x00-\x1f]', "_", part)
        parts.append(part)
    return "/".join(parts[-8:]) or "未命名.md"


def scan_local_directory(raw_path: str, shelf: str) -> dict[str, Any]:
    cleaned_path = raw_path.strip().strip('"').strip("'")
    if not cleaned_path:
        raise HTTPException(status_code=422, detail="请填写要扫描的本机目录")
    expanded = os.path.expandvars(os.path.expanduser(cleaned_path))
    root = Path(expanded)
    try:
        root = root.resolve()
    except Exception:
        raise HTTPException(status_code=422, detail="目录路径无法识别")
    if not root.exists():
        raise HTTPException(status_code=422, detail="目录不存在，请检查路径是否正确")
    if not root.is_dir():
        raise HTTPException(status_code=422, detail="该路径不是文件夹")

    lower_parts = [part.lower() for part in root.parts]
    if len(root.parts) <= 1 or root.name.lower() in ("windows", "program files", "program files (x86)"):
        raise HTTPException(status_code=422, detail="请选择更具体的项目目录，不要扫描整个磁盘或系统目录")
    try:
        if root == Path.home().resolve():
            raise HTTPException(status_code=422, detail="请不要直接扫描整个用户主目录，请选择具体的技能目录或项目目录")
    except HTTPException:
        raise
    except Exception:
        pass
    if lower_parts and lower_parts[-1] in ("users", "appdata", "programdata", "system32"):
        raise HTTPException(status_code=422, detail="请选择更具体的项目目录（例如 .workbuddy/skills 或项目下的 prompts 文件夹）")

    candidates: list[Path] = []
    too_many = False
    for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        current = Path(dirpath)
        try:
            depth = len(current.relative_to(root).parts)
        except ValueError:
            depth = 0
        dirnames[:] = sorted(
            d for d in dirnames
            if d.lower() not in SCAN_SKIP_DIRS and not (d.startswith(".") and d.lower() != ".workbuddy")
        )
        if depth >= MAX_SCAN_DEPTH:
            dirnames[:] = []
        for filename in sorted(filenames):
            full = current / filename
            if classify_scan_file(full) is None:
                continue
            candidates.append(full)
            if len(candidates) >= MAX_SCAN_CANDIDATES:
                too_many = True
                break
        if too_many:
            break

    shelf_name = (shelf or "").strip() or IMPORT_SHELF
    attempted = 0
    result: dict[str, Any] = {
        "added": 0, "updated": 0, "unchanged": 0, "skipped": 0,
        "skipped_files": [], "shelf": shelf_name, "path": str(root).replace("\\", "/"),
        "candidates": len(candidates), "truncated": too_many,
    }

    conn = get_conn()
    try:
        for full in candidates:
            attempted += 1
            try:
                size = full.stat().st_size
            except OSError:
                result["skipped"] += 1
                result["skipped_files"].append(f"{full.name}（无法读取）")
                continue
            if size == 0:
                result["skipped"] += 1
                continue
            if size > MAX_FILE_BYTES:
                result["skipped"] += 1
                result["skipped_files"].append(f"{full.name}（超过 600 KB）")
                continue
            try:
                data = full.read_bytes()
            except OSError:
                result["skipped"] += 1
                result["skipped_files"].append(f"{full.name}（读取失败）")
                continue
            if b"\x00" in data[:4096]:
                result["skipped"] += 1
                result["skipped_files"].append(f"{full.name}（二进制文件）")
                continue
            text = decode_bytes(data)
            source_path = "file://" + str(full).replace("\\", "/")
            status, _ = upsert_import(conn, source_path, text, shelf_name)
            result[status] = result.get(status, 0) + 1
    finally:
        conn.close()
    return result


# ---------------------------------------------------------------------------
# 自动中文翻译（DeepSeek，OpenAI 兼容的 /chat/completions 接口）
# ---------------------------------------------------------------------------

CJK_RE = re.compile(r"[\u4e00-\u9fff]")
EN_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'\-]+")
URL_RE = re.compile(r"https?://[^\s<>()\[\]\"']+")
INLINE_CODE_RE = re.compile(r"`+[^`\n]+?`+")
XML_TAG_RE = re.compile(r"</?[A-Za-z][^>\n]*>")
KEEP_RE = re.compile(r"\[\[KEEP_(\d+)\]\]")
FENCE_LINE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
PROMPT_WRAPPER_RE = re.compile(
    r"(?P<prefix>##\s*提示词原文\s*\n+(?P<fence>`{3,})text[ \t]*\n)"
    r"(?P<body>[\s\S]*?)"
    r"(?P<suffix>\n(?P=fence)[ \t]*\n+##\s*用法说明\b[\s\S]*)\Z"
)
TRANSLATE_TIMEOUT = float(os.environ.get("FOLIO_TRANSLATE_TIMEOUT", "180") or "180")

TRANSLATE_PROMPT_SYSTEM = """You are a senior technical translator localizing agent prompts for Chinese software engineers. Translate the English prompt into accurate, natural Simplified Chinese. Output only the translation: no notes, no preamble, no wrapping code fence.

Rules:
- Preserve the original structure, paragraph breaks, line breaks, lists and tone.
- Keep every placeholder token like [[KEEP_0]] exactly as written, in the same order.
- Keep XML tags, Markdown syntax, commands, flags, file paths, URLs, variable names and product/model names (for example Claude Opus 5.6, claude-opus-5-6) unchanged.
- Keep bracketed fill-in placeholders such as [topic] unchanged.
- Terminology: agent → 智能体；subagent → 子智能体；prose（when it means text rather than code）→ 说明文字（不要译成“散文”）；review → 评审；verification → 验证。
- Translate the instructions faithfully; do not add explanations, examples or extra requirements."""

TRANSLATE_DOC_SYSTEM = """You are a senior software-engineering translator localizing internal agent skills and technical docs for Chinese engineers. Translate the user's English Markdown into accurate, idiomatic Simplified Chinese. Output only the translated Markdown: no notes, no preamble, no wrapping code fence.

Rules:
- Preserve Markdown structure: heading levels, list markers, tables, blockquotes, emphasis and blank-line grouping.
- Keep every placeholder token like [[KEEP_0]] exactly as written, in the same order. Placeholders stand for fenced code blocks, inline code, URLs, XML/HTML tags, file paths and commands that must not be translated or reformatted.
- Never translate inside a placeholder and never invent replacement code.
- Keep skill names, slash commands (for example /poteto-mode, /swarm), file paths, flags, identifiers and product/model names unchanged.
- Terminology: agent → 智能体；subagent → 子智能体；skill → 技能；prompt → 提示词；prose (agent-facing text) → 说明文字（不要译成“散文”）；playbook / lint / token / diff / commit / PR / CI / fixture / benchmark / harness 可保留英文；review → 评审；verification → 验证；evidence → 证据。
- Use natural technical Chinese. Do not translate word-for-word when a concise idiomatic phrasing is clearer. Do not add explanations or extra content."""


class TranslationError(Exception):
    pass


def content_digest(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8", errors="replace")).hexdigest()


def _language_metrics(text: str) -> tuple[int, int, float]:
    body = text or ""
    if body.startswith("---"):
        _, stripped = split_frontmatter(body)
        if stripped.strip():
            body = stripped
    clean = URL_RE.sub("", body)
    cjk = len(CJK_RE.findall(clean))
    words = len(EN_WORD_RE.findall(clean))
    return cjk, words, (words / max(cjk, 1))


def is_english_content(content: str) -> bool:
    """判断正文是否以英文为主、值得自动翻译成中文。"""
    _, words, ratio = _language_metrics(content)
    return words >= 10 and ratio >= 0.13


def _protect_for_translation(text: str) -> tuple[str, list[str]]:
    """把代码块、行内代码、XML 标签与 URL 换成占位符，翻译后再原样还原。"""
    store: list[str] = []

    def keep(value: str) -> str:
        store.append(value)
        return f"[[KEEP_{len(store) - 1}]]"

    lines = text.split("\n")
    out_lines: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        fence_match = FENCE_LINE_RE.match(line)
        if fence_match:
            fence_char = fence_match.group(1)[0]
            fence_len = len(fence_match.group(1))
            block = [line]
            i += 1
            while i < len(lines):
                block.append(lines[i])
                close = FENCE_LINE_RE.match(lines[i])
                i += 1
                if close and close.group(1)[0] == fence_char and len(close.group(1)) >= fence_len and lines[i - 1].strip() == close.group(1):
                    break
            out_lines.append(keep("\n".join(block)))
            continue
        protected = INLINE_CODE_RE.sub(lambda m: keep(m.group(0)), line)
        protected = XML_TAG_RE.sub(lambda m: keep(m.group(0)), protected)
        protected = URL_RE.sub(lambda m: keep(m.group(0)), protected)
        out_lines.append(protected)
        i += 1
    return "\n".join(out_lines), store


def _restore_translation(text: str, store: list[str]) -> str:
    if not store:
        if "[[KEEP_" in text:
            raise TranslationError("翻译结果包含无法还原的占位符，请重试")
        return text
    indices = {int(m.group(1)) for m in KEEP_RE.finditer(text)}
    if indices != set(range(len(store))):
        missing = sorted(set(range(len(store))) - indices)
        raise TranslationError(f"翻译结果丢失了 {len(missing)} 个需保留片段，请重试")
    restored = KEEP_RE.sub(lambda m: store[int(m.group(1))], text)
    if "[[KEEP_" in restored:
        raise TranslationError("翻译结果包含无法还原的占位符，请重试")
    return restored


def _split_masked(masked: str, limit: int = TRANSLATE_MAX_CHUNK) -> list[str]:
    if len(masked) <= limit:
        return [masked]
    chunks: list[str] = []
    cur: list[str] = []
    cur_len = 0
    for line in masked.split("\n"):
        cur.append(line)
        cur_len += len(line) + 1
        if cur_len >= limit and (not line.strip() or cur_len > int(limit * 1.6)):
            chunks.append("\n".join(cur))
            cur = []
            cur_len = 0
    if cur:
        chunks.append("\n".join(cur))
    return [c for c in chunks if c.strip()]


def _strip_wrapping_fence(text: str) -> str:
    stripped = text.strip()
    match = re.match(r"^`{3,}[A-Za-z0-9_-]*[ \t]*\n([\s\S]*?)\n`{3,}[ \t]*$", stripped)
    return match.group(1).strip() if match else stripped


def _extract_api_error(response: requests.Response) -> str:
    try:
        data = response.json()
        err = data.get("error") if isinstance(data, dict) else None
        if isinstance(err, dict):
            return str(err.get("message") or err)
        if isinstance(data, dict):
            return str(data.get("message") or data.get("detail") or data)
    except Exception:
        pass
    return (response.text or "")[:200]


# ------------------------------ LLM 接入配置 ------------------------------

LLM_TEST_TIMEOUT = float(os.environ.get("FOLIO_LLM_TEST_TIMEOUT", "25") or "25")


class LLMConfigError(Exception):
    pass


def normalize_base_url(url: str) -> str:
    """把用户填的接口地址规整成 Base URL：去掉末尾斜杠与误填的 /chat/completions。"""
    value = (url or "").strip()
    value = re.sub(r"/+$", "", value)
    value = re.sub(r"/chat/completions$", "", value, flags=re.I)
    return value.rstrip("/")


def mask_api_key(key: str) -> str:
    k = (key or "").strip()
    if not k:
        return ""
    if len(k) <= 8:
        return "••••"
    return k[:3] + "…" + k[-4:]


def read_saved_llm_config() -> dict[str, Any] | None:
    """读取保存在本机 SQLite settings 表里的 LLM 配置；没有或损坏时返回 None。"""
    try:
        conn = get_conn()
        try:
            row = conn.execute(
                "SELECT value, updated_at FROM settings WHERE key = ?", (LLM_SETTINGS_KEY,)
            ).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    if not row:
        return None
    try:
        data = json.loads(row["value"] or "{}")
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    return {
        "base_url": normalize_base_url(str(data.get("base_url") or "")),
        "api_key": str(data.get("api_key") or "").strip(),
        "model": str(data.get("model") or "").strip(),
        "updated_at": row["updated_at"] or str(data.get("updated_at") or ""),
    }


def effective_llm_config() -> dict[str, Any]:
    """当前生效的 LLM 配置：界面保存的配置 > 环境变量 > 未配置。"""
    saved = read_saved_llm_config() or {}
    saved_key = (saved.get("api_key") or "").strip()
    if saved_key:
        return {
            "api_key": saved_key,
            "base_url": saved.get("base_url") or LLM_DEFAULT_BASE_URL,
            "model": saved.get("model") or LLM_DEFAULT_MODEL,
            "source": "custom",
            "updated_at": saved.get("updated_at") or "",
        }
    if ENV_TRANSLATE_API_KEY:
        return {
            "api_key": ENV_TRANSLATE_API_KEY,
            "base_url": ENV_TRANSLATE_BASE_URL,
            "model": ENV_TRANSLATE_MODEL,
            "source": "env",
            "updated_at": "",
        }
    return {
        "api_key": "",
        "base_url": saved.get("base_url") or ENV_TRANSLATE_BASE_URL or LLM_DEFAULT_BASE_URL,
        "model": saved.get("model") or ENV_TRANSLATE_MODEL or LLM_DEFAULT_MODEL,
        "source": "none",
        "updated_at": saved.get("updated_at") or "",
    }


def validate_llm_fields(base_url: str, model: str) -> tuple[str, str]:
    """校验并规整接口地址与模型名；不合法时抛 LLMConfigError。"""
    base = normalize_base_url(base_url)
    if not base:
        raise LLMConfigError("请填写接口地址，例如 https://api.deepseek.com")
    if len(base) > 400:
        raise LLMConfigError("接口地址过长")
    if not re.match(r"^https?://[^\s/]+", base, re.I):
        raise LLMConfigError("接口地址需要以 http:// 或 https:// 开头")
    if any(ch.isspace() for ch in base):
        raise LLMConfigError("接口地址中不能包含空格")
    name = (model or "").strip()
    if not name:
        raise LLMConfigError("请填写模型名称，例如 deepseek-chat")
    if len(name) > 120:
        raise LLMConfigError("模型名称过长")
    if any(ch in name for ch in "\r\n\t"):
        raise LLMConfigError("模型名称中不能包含换行或制表符")
    return base, name


def _translation_counts() -> dict[str, int]:
    conn = get_conn()
    try:
        rows = conn.execute("SELECT content, zh_status FROM books").fetchall()
    finally:
        conn.close()
    counts = {"translated": 0, "pending": 0, "failed": 0, "untranslated": 0, "english_total": 0}
    for row in rows:
        status = row["zh_status"] or "none"
        english = is_english_content(row["content"])
        if status == "done":
            counts["translated"] += 1
            if english:
                counts["english_total"] += 1
            continue
        if not english:
            continue
        counts["english_total"] += 1
        if status in ("pending", "translating"):
            counts["pending"] += 1
        elif status == "failed":
            counts["failed"] += 1
        else:
            counts["untranslated"] += 1
    return counts


def llm_public_status() -> dict[str, Any]:
    """返回给前端的 LLM 状态：永不包含完整 API Key。"""
    cfg = effective_llm_config()
    saved = read_saved_llm_config() or {}
    return {
        "configured": bool(cfg["api_key"]),
        "source": cfg["source"],
        "base_url": cfg["base_url"],
        "model": cfg["model"],
        "key_hint": mask_api_key(cfg["api_key"]),
        "has_saved": bool(str(saved.get("api_key") or "").strip()),
        "saved_base_url": saved.get("base_url") or "",
        "saved_model": saved.get("model") or "",
        "env_available": bool(ENV_TRANSLATE_API_KEY),
        "env_base_url": ENV_TRANSLATE_BASE_URL if ENV_TRANSLATE_API_KEY else "",
        "env_model": ENV_TRANSLATE_MODEL if ENV_TRANSLATE_API_KEY else "",
        "updated_at": cfg["updated_at"],
        "auto_translate": AUTO_TRANSLATE,
        "worker_running": translation_worker_running(),
        "stats": _translation_counts(),
    }


def test_llm_connection(base_url: str, api_key: str, model: str) -> dict[str, Any]:
    """用一条极短的对话请求验证接口地址、密钥与模型是否可用。"""
    url = base_url + "/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": "You are a connectivity check. Reply with the single word OK."},
            {"role": "user", "content": "ping"},
        ],
        "temperature": 0,
        "max_tokens": 8,
        "stream": False,
    }
    started = time.time()
    try:
        resp = requests.post(url, headers=headers, json=payload, timeout=LLM_TEST_TIMEOUT)
    except requests.Timeout:
        return {"ok": False, "error": "连接超时。请检查接口地址是否可达，或稍后重试。"}
    except requests.RequestException as exc:
        return {"ok": False, "error": f"连接失败：{type(exc).__name__}。请检查接口地址与网络。"}
    latency = int((time.time() - started) * 1000)
    if resp.status_code == 200:
        try:
            data = resp.json()
            content = data["choices"][0]["message"]["content"] or ""
        except Exception:
            return {"ok": False, "error": "接口返回的内容不是 OpenAI 兼容格式（缺少 choices[0].message.content）。"}
        return {
            "ok": True,
            "model": str(data.get("model") or model),
            "latency_ms": latency,
            "reply": content.strip()[:60],
        }
    if resp.status_code in (401, 403):
        error = f"鉴权失败（{resp.status_code}）：API Key 无效，或没有调用该模型的权限。"
    elif resp.status_code == 404:
        error = "接口地址不对（404）：请检查 Base URL，通常写到 /v1 即可，不要带 /chat/completions。"
    elif resp.status_code == 402:
        error = "额度不足或余额用尽（402）。"
    elif resp.status_code == 429:
        error = "请求过于频繁或额度受限（429），请稍后重试。"
    else:
        detail = _extract_api_error(resp)
        error = f"接口返回错误（{resp.status_code}）：{detail[:160]}"
    return {"ok": False, "error": error, "status": resp.status_code, "latency_ms": latency}


def _call_translate_api(text: str, system_prompt: str) -> tuple[str, str]:
    cfg = effective_llm_config()
    api_key, base_url, model = cfg["api_key"], cfg["base_url"], cfg["model"]
    if not api_key:
        raise TranslationError("未配置 LLM 服务：请在左侧「LLM 接入」里填写 API，或设置环境变量 DEEPSEEK_API_KEY")
    if not text.strip():
        return "", model
    url = base_url + "/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": text},
        ],
        "temperature": 0.2,
        "max_tokens": 8000,
        "stream": False,
    }
    last_error = "翻译服务调用失败"
    for attempt in range(3):
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=TRANSLATE_TIMEOUT)
        except requests.RequestException as exc:
            last_error = f"连接翻译服务失败：{type(exc).__name__}"
            if attempt < 2:
                time.sleep(1.2 * (attempt + 1))
                continue
            raise TranslationError(last_error)
        if resp.status_code == 200:
            try:
                data = resp.json()
                content = data["choices"][0]["message"]["content"] or ""
            except Exception:
                raise TranslationError("翻译服务返回了无法解析的内容")
            content = _strip_wrapping_fence(content)
            if not content.strip():
                raise TranslationError("翻译服务返回了空结果")
            return content, str(data.get("model") or model)
        detail = _extract_api_error(resp)
        if resp.status_code in (401, 403):
            raise TranslationError("翻译服务鉴权失败：请到左侧「LLM 接入」检查 API Key 是否有效")
        if resp.status_code == 402:
            raise TranslationError("翻译服务额度不足或余额用尽")
        if resp.status_code in (429, 500, 502, 503, 504) and attempt < 2:
            last_error = f"翻译服务暂时不可用（{resp.status_code}）"
            time.sleep(1.2 * (attempt + 1))
            continue
        raise TranslationError(f"翻译服务返回错误（{resp.status_code}）：{detail[:160]}")
    raise TranslationError(last_error)


def _translate_masked(masked: str, store: list[str], system_prompt: str) -> tuple[str, str]:
    outputs: list[str] = []
    model_used = effective_llm_config()["model"]
    for chunk in _split_masked(masked):
        text, model_used = _call_translate_api(chunk, system_prompt)
        outputs.append(text.strip())
    translated = "\n\n".join(outputs)
    return _restore_translation(translated, store), model_used


def translate_content(content: str, title: str = "", book_type: str = "prompt") -> tuple[str, str]:
    """把英文正文翻译成简体中文；返回 (中文版正文, 实际使用的模型名)。"""
    content = (content or "").replace("\r\n", "\n").replace("\r", "\n")
    if not content.strip():
        raise TranslationError("正文为空，无法翻译")

    # 1) 本馆的提示词书：保留中文元信息与用法说明，只翻译「提示词原文」代码块里的 prompt
    wrapper = PROMPT_WRAPPER_RE.search(content)
    if wrapper:
        inner = wrapper.group("body")
        masked, store = _protect_for_translation(inner)
        translated, model_used = _translate_masked(masked, store, TRANSLATE_PROMPT_SYSTEM)
        translated = translated.strip()
        if not CJK_RE.search(translated):
            raise TranslationError("翻译结果不含中文，已放弃写入")
        result = content[:wrapper.start("body")] + translated + content[wrapper.end("body"):]
        return result, model_used

    # 2) SKILL.md / 普通英文文档：去掉 frontmatter 后翻译正文，代码块与标签保持原样
    _, body = split_frontmatter(content)
    body = (body if body.strip() else content).strip("\n")
    masked, store = _protect_for_translation(body)
    translated, model_used = _translate_masked(masked, store, TRANSLATE_DOC_SYSTEM)
    translated = translated.strip()
    if not CJK_RE.search(translated):
        raise TranslationError("翻译结果不含中文，已放弃写入")
    return translated + "\n", model_used


# ------------------------------ 后台翻译队列 ------------------------------

TRANSLATION_QUEUE: "queue.Queue[tuple[int, str]]" = queue.Queue()
_TRANSLATION_LOCK = threading.Lock()
_TRANSLATION_JOBS: set[tuple[int, str]] = set()
_TRANSLATION_WORKER_STARTED = False


def translation_worker_running() -> bool:
    return _TRANSLATION_WORKER_STARTED


def enqueue_translation(book_id: int, expected_hash: str) -> bool:
    if not _TRANSLATION_WORKER_STARTED:
        return False
    job = (book_id, expected_hash)
    with _TRANSLATION_LOCK:
        if job in _TRANSLATION_JOBS:
            return True
        _TRANSLATION_JOBS.add(job)
    TRANSLATION_QUEUE.put(job)
    return True


def _translation_job_done(job: tuple[int, str]) -> None:
    with _TRANSLATION_LOCK:
        _TRANSLATION_JOBS.discard(job)


def _run_translation_job(book_id: int, expected_hash: str) -> None:
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
        if not row:
            return
        if content_digest(row["content"]) != expected_hash or not is_english_content(row["content"]):
            return
        if row["zh_status"] not in ("pending", "translating"):
            return
        with WRITE_LOCK:
            current = conn.execute("SELECT content FROM books WHERE id = ?", (book_id,)).fetchone()
            if not current or content_digest(current["content"]) != expected_hash:
                return
            conn.execute(
                "UPDATE books SET zh_status='translating', zh_hash=?, zh_error='', zh_updated_at=? WHERE id=?",
                (expected_hash, now_iso(), book_id),
            )
            conn.commit()
        started = time.time()
        log.info("开始翻译 %s《%s》", row["catalog_no"], row["title"])
        try:
            zh, model_used = translate_content(row["content"], title=row["title"], book_type=row["type"])
        except Exception as exc:
            with WRITE_LOCK:
                current = conn.execute("SELECT content FROM books WHERE id = ?", (book_id,)).fetchone()
                if current and content_digest(current["content"]) == expected_hash:
                    conn.execute(
                        "UPDATE books SET zh_status='failed', zh_error=?, zh_updated_at=? WHERE id=?",
                        (str(exc)[:400], now_iso(), book_id),
                    )
                    conn.commit()
            log.warning("翻译失败 %s《%s》：%s", row["catalog_no"], row["title"], exc)
            return
        with WRITE_LOCK:
            current = conn.execute("SELECT content FROM books WHERE id = ?", (book_id,)).fetchone()
            if current and content_digest(current["content"]) == expected_hash:
                conn.execute(
                    "UPDATE books SET zh_content=?, zh_status='done', zh_error='', zh_model=?, zh_hash=?, zh_updated_at=? WHERE id=?",
                    (zh, model_used or effective_llm_config()["model"], expected_hash, now_iso(), book_id),
                )
                conn.commit()
                log.info("翻译完成 %s《%s》 %.1fs", row["catalog_no"], row["title"], time.time() - started)
            elif current:
                new_hash = content_digest(current["content"])
                conn.execute(
                    "UPDATE books SET zh_status='pending', zh_hash=?, zh_error='' WHERE id=? AND zh_status='translating'",
                    (new_hash, book_id),
                )
                conn.commit()
                enqueue_translation(book_id, new_hash)
    finally:
        conn.close()


def _translation_worker_loop() -> None:
    while True:
        job = TRANSLATION_QUEUE.get()
        try:
            for attempt in range(3):
                try:
                    _run_translation_job(*job)
                    break
                except sqlite3.OperationalError as exc:
                    if attempt == 2:
                        raise
                    log.warning("翻译任务遇到数据库忙，稍后重试（%d/3）：%s", attempt + 1, exc)
                    time.sleep(0.8 * (attempt + 1))
        except Exception as exc:  # 后台线程不能因单本书失败而退出
            log.warning("翻译任务异常：%s", exc)
        finally:
            _translation_job_done(job)
            TRANSLATION_QUEUE.task_done()


def _refresh_translation_states(conn: sqlite3.Connection) -> int:
    """启动时把英文书的翻译状态对齐到当前正文，并返回需要排队的数量。"""
    rows = conn.execute("SELECT id, content, zh_status, zh_hash FROM books").fetchall()
    queued: list[tuple[int, str]] = []
    for row in rows:
        digest = content_digest(row["content"])
        status = row["zh_status"] or "none"
        if not is_english_content(row["content"]):
            if status != "none":
                conn.execute(
                    "UPDATE books SET zh_content='', zh_status='none', zh_hash=?, zh_error='', zh_model='', zh_updated_at=NULL WHERE id=?",
                    (digest, row["id"]),
                )
            elif not row["zh_hash"]:
                conn.execute("UPDATE books SET zh_hash=? WHERE id=?", (digest, row["id"]))
            continue
        if row["zh_hash"] != digest or status == "none":
            conn.execute(
                "UPDATE books SET zh_content='', zh_status='pending', zh_hash=?, zh_error='', zh_model='', zh_updated_at=NULL WHERE id=?",
                (digest, row["id"]),
            )
            queued.append((row["id"], digest))
        elif status in ("pending", "translating"):
            conn.execute("UPDATE books SET zh_status='pending', zh_error='' WHERE id=?", (row["id"],))
            queued.append((row["id"], digest))
        # done / failed 且 hash 一致：保持现状；失败的任务不自动重试，交给用户手动重试
    conn.commit()
    for book_id, digest in queued:
        enqueue_translation(book_id, digest)
    return len(queued)


def ensure_translation_worker() -> bool:
    """有可用 LLM 配置时确保后台翻译线程已启动；返回线程当前是否在运行。"""
    global _TRANSLATION_WORKER_STARTED
    if not AUTO_TRANSLATE:
        return False
    if not effective_llm_config()["api_key"]:
        return False
    with _TRANSLATION_LOCK:
        if not _TRANSLATION_WORKER_STARTED:
            _TRANSLATION_WORKER_STARTED = True
            threading.Thread(target=_translation_worker_loop, name="folio-translate", daemon=True).start()
    return True


def requeue_untranslated(include_failed: bool = True) -> int:
    """把缺少中文版（以及可选：翻译失败、正文已改）的英文书重新排队；返回新排队数量。"""
    if not translation_worker_running():
        return 0
    conn = get_conn()
    try:
        rows = conn.execute("SELECT id, content, zh_status, zh_hash FROM books").fetchall()
        pending_jobs: list[tuple[int, str]] = []
        with WRITE_LOCK:
            for row in rows:
                if not is_english_content(row["content"]):
                    continue
                digest = content_digest(row["content"])
                status = row["zh_status"] or "none"
                if status == "done" and row["zh_hash"] == digest:
                    continue
                if status == "failed" and not include_failed and row["zh_hash"] == digest:
                    continue
                conn.execute(
                    "UPDATE books SET zh_content='', zh_status='pending', zh_hash=?, zh_error='', zh_model='', zh_updated_at=NULL WHERE id=?",
                    (digest, row["id"]),
                )
                pending_jobs.append((row["id"], digest))
            conn.commit()
        for book_id, digest in pending_jobs:
            enqueue_translation(book_id, digest)
        return len(pending_jobs)
    finally:
        conn.close()


def start_translation_worker() -> int:
    """按配置启动后台翻译线程；返回排队数量。"""
    if not AUTO_TRANSLATE:
        log.info("自动翻译已关闭（FOLIO_AUTO_TRANSLATE=0）")
        return 0
    if not ensure_translation_worker():
        log.warning("自动翻译未启用：尚未接入 LLM API（可在网页左侧「LLM 接入」中配置，或设置 DEEPSEEK_API_KEY）")
        return 0
    cfg = effective_llm_config()
    conn = get_conn()
    try:
        with WRITE_LOCK:
            count = _refresh_translation_states(conn)
    finally:
        conn.close()
    log.info("自动翻译已启用 · 模型 %s（%s）· 新排队 %d 本", cfg["model"], cfg["source"], count)
    return count


def _apply_translation_after_write(
    conn: sqlite3.Connection, book_id: int, old_row: sqlite3.Row | None, new_content: str
) -> bool:
    """正文写入后同步调整翻译状态；返回是否应把新任务放进后台队列。须在 WRITE_LOCK 内调用。"""
    new_hash = content_digest(new_content)
    if not is_english_content(new_content):
        conn.execute(
            "UPDATE books SET zh_content='', zh_status='none', zh_hash=?, zh_error='', zh_model='', zh_updated_at=NULL WHERE id=?",
            (new_hash, book_id),
        )
        return False
    if old_row is not None:
        old_status = old_row["zh_status"] or "none"
        if (old_row["zh_hash"] or "") == new_hash and old_status in ("done", "pending", "translating", "failed"):
            # 正文没变：保留已有译文 / 进行中的任务 / 失败状态（失败不自动重试）
            return False
    worker = translation_worker_running()
    conn.execute(
        "UPDATE books SET zh_content='', zh_status=?, zh_hash=?, zh_error='', zh_model='', zh_updated_at=NULL WHERE id=?",
        ("pending" if worker else "none", new_hash, book_id),
    )
    return worker


def _translate_sync(book_id: int) -> dict[str, Any]:
    """无后台线程时同步翻译（测试或关闭自动线程时使用）。"""
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="这本书不在馆藏中，可能已被移出")
        if not is_english_content(row["content"]):
            raise HTTPException(status_code=422, detail="这本书不需要翻译：正文不是英文，或英文内容过少")
        digest = content_digest(row["content"])
        with WRITE_LOCK:
            conn.execute(
                "UPDATE books SET zh_status='translating', zh_hash=?, zh_error='', zh_content='', zh_model='', zh_updated_at=NULL WHERE id=?",
                (digest, book_id),
            )
            conn.commit()
        try:
            zh, model_used = translate_content(row["content"], title=row["title"], book_type=row["type"])
        except TranslationError as exc:
            with WRITE_LOCK:
                conn.execute(
                    "UPDATE books SET zh_status='failed', zh_error=?, zh_updated_at=? WHERE id=?",
                    (str(exc)[:400], now_iso(), book_id),
                )
                conn.commit()
            raise HTTPException(status_code=502, detail=f"自动翻译失败：{exc}")
        with WRITE_LOCK:
            current = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
            if not current:
                raise HTTPException(status_code=404, detail="这本书不在馆藏中，可能已被移出")
            if content_digest(current["content"]) != digest:
                new_hash = content_digest(current["content"])
                conn.execute(
                    "UPDATE books SET zh_status=?, zh_hash=?, zh_error='' WHERE id=?",
                    ("pending" if translation_worker_running() else "none", new_hash, book_id),
                )
                conn.commit()
                if translation_worker_running():
                    enqueue_translation(book_id, new_hash)
            else:
                conn.execute(
                    "UPDATE books SET zh_content=?, zh_status='done', zh_error='', zh_model=?, zh_hash=?, zh_updated_at=? WHERE id=?",
                    (zh, model_used or effective_llm_config()["model"], digest, now_iso(), book_id),
                )
                conn.commit()
            current = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
    finally:
        conn.close()
    return row_to_book(current, with_content=True)


# ---------------------------------------------------------------------------
# FastAPI
# ---------------------------------------------------------------------------


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    start_translation_worker()
    log.info("API 就绪 · 数据库 %s · 端口 %s", DB_PATH, PORT)
    yield


app = FastAPI(title="Prompt 图书馆", version="1.0.0", lifespan=lifespan)


@app.exception_handler(RequestValidationError)
async def _validation_handler(_request: Request, _exc: RequestValidationError):
    return JSONResponse(status_code=422, content={"detail": "请求内容不完整或格式不正确"})


@app.middleware("http")
async def _no_cache_api(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    elif path.startswith("/static/"):
        # 静态资源带 ETag / Last-Modified：允许浏览器缓存，但每次使用前必须回源校验，
        # 避免更新前端文件后浏览器继续用旧脚本（表现为新界面缺功能）。
        response.headers["Cache-Control"] = "no-cache"
    return response


class BookPayload(BaseModel):
    title: str = ""
    type: Literal["prompt", "skill"] = "prompt"
    shelf: str = ""
    summary: str = ""
    tags: list[str] | str = ""
    content: str = ""


class FavoritePayload(BaseModel):
    favorite: bool


class UploadFilePayload(BaseModel):
    path: str = ""
    name: str = ""
    content: str = ""
    content_b64: str = ""


class UploadPayload(BaseModel):
    files: list[UploadFilePayload] = []
    shelf: str = ""


class ScanPayload(BaseModel):
    path: str = ""
    shelf: str = ""


@app.get("/")
def index() -> FileResponse:
    return FileResponse(
        STATIC_DIR / "index.html",
        headers={"Cache-Control": "no-store"},
        media_type="text/html; charset=utf-8",
    )


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"ok": True, "name": "Prompt 图书馆", "version": "1.0.0"}


@app.get("/api/meta")
def get_meta() -> dict[str, Any]:
    conn = get_conn()
    try:
        rows = conn.execute(
            """
            SELECT shelf, COUNT(*) AS count,
                   SUM(CASE WHEN type = 'prompt' THEN 1 ELSE 0 END) AS prompt_count,
                   SUM(CASE WHEN type = 'skill' THEN 1 ELSE 0 END) AS skill_count,
                   SUM(favorite) AS favorite_count,
                   MAX(updated_at) AS updated_at,
                   MIN(id) AS first_id
            FROM books GROUP BY shelf ORDER BY first_id ASC
            """
        ).fetchall()
        shelves = [
            {
                "name": r["shelf"], "count": r["count"], "prompt_count": r["prompt_count"],
                "skill_count": r["skill_count"], "favorite_count": r["favorite_count"],
                "updated_at": r["updated_at"],
            }
            for r in rows
        ]
        totals = conn.execute(
            """
            SELECT COUNT(*) AS total,
                   SUM(CASE WHEN type = 'prompt' THEN 1 ELSE 0 END) AS prompts,
                   SUM(CASE WHEN type = 'skill' THEN 1 ELSE 0 END) AS skills,
                   SUM(favorite) AS favorites,
                   SUM(word_count) AS words,
                   MAX(updated_at) AS last_updated
            FROM books
            """
        ).fetchone()
    finally:
        conn.close()
    return {
        "shelves": shelves,
        "stats": {
            "total": totals["total"] or 0,
            "prompts": totals["prompts"] or 0,
            "skills": totals["skills"] or 0,
            "shelves": len(shelves),
            "favorites": totals["favorites"] or 0,
            "words": totals["words"] or 0,
            "last_updated": totals["last_updated"],
        },
        "vault_path": str(VAULT_DIR),
    }


@app.get("/api/books")
def list_books(
    q: str = "",
    type: str = "",
    shelf: str = "",
    favorite: str = "",
    sort: str = "default",
) -> dict[str, Any]:
    where: list[str] = []
    params: list[Any] = []
    query = (q or "").strip()
    if query:
        like = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where.append(
            "(title LIKE ? ESCAPE '\\' OR summary LIKE ? ESCAPE '\\' "
            "OR tags LIKE ? ESCAPE '\\' OR content LIKE ? ESCAPE '\\' "
            "OR zh_content LIKE ? ESCAPE '\\' "
            "OR catalog_no LIKE ? ESCAPE '\\' OR shelf LIKE ? ESCAPE '\\')"
        )
        params.extend([like] * 7)
    if type in ("prompt", "skill"):
        where.append("type = ?")
        params.append(type)
    if shelf:
        where.append("shelf = ?")
        params.append(shelf)
    if favorite in ("1", "true", "yes"):
        where.append("favorite = 1")
    sql_where = (" WHERE " + " AND ".join(where)) if where else ""
    order = {
        "default": "id ASC",
        "opened": "CASE WHEN opened_at IS NULL THEN 1 ELSE 0 END ASC, opened_at DESC, id ASC",
        "updated": "updated_at DESC, id DESC",
        "created": "created_at DESC, id DESC",
        "title": "title COLLATE NOCASE ASC, id ASC",
    }.get(sort, "id ASC")
    conn = get_conn()
    try:
        rows = conn.execute(f"SELECT * FROM books{sql_where} ORDER BY {order}", params).fetchall()
    finally:
        conn.close()
    items = [row_to_book(r, with_content=False) for r in rows]
    return {"items": items, "total": len(items)}


@app.get("/api/books/{book_id}")
def open_book(book_id: int) -> dict[str, Any]:
    conn = get_conn()
    try:
        with WRITE_LOCK:
            row = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="这本书不在馆藏中，可能已被移出")
            stamp = now_iso()
            conn.execute(
                "UPDATE books SET read_count = read_count + 1, opened_at = ? WHERE id = ?",
                (stamp, book_id),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
    finally:
        conn.close()
    return row_to_book(row, with_content=True)


def _peek_book(book_id: int) -> dict[str, Any]:
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="这本书不在馆藏中，可能已被移出")
        return row_to_book(row, with_content=True)
    finally:
        conn.close()


@app.get("/api/books/{book_id}/peek")
def peek_book(book_id: int) -> dict[str, Any]:
    """读取完整馆藏（含正文与中文版），不增加取阅次数；用于翻译轮询与编辑回填。"""
    return _peek_book(book_id)


@app.get("/api/books/{book_id}/edit")
def edit_book_data(book_id: int) -> dict[str, Any]:
    """编辑前读取完整馆藏，不增加取阅次数。"""
    return _peek_book(book_id)


@app.post("/api/books/{book_id}/translate")
def translate_book(book_id: int) -> dict[str, Any]:
    """重新排队 / 同步生成这本书的中文版。"""
    conn = get_conn()
    try:
        with WRITE_LOCK:
            row = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="这本书不在馆藏中，可能已被移出")
            if not is_english_content(row["content"]):
                raise HTTPException(status_code=422, detail="这本书不需要翻译：正文不是英文，或英文内容过少")
            digest = content_digest(row["content"])
            if translation_worker_running():
                conn.execute(
                    "UPDATE books SET zh_content='', zh_status='pending', zh_hash=?, zh_error='', zh_model='', zh_updated_at=NULL WHERE id=?",
                    (digest, book_id),
                )
                conn.commit()
                enqueue_translation(book_id, digest)
                row = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
                return row_to_book(row, with_content=True)
    finally:
        conn.close()
    return _translate_sync(book_id)


# ------------------------------ LLM 接入接口 ------------------------------


class LLMSettingsPayload(BaseModel):
    base_url: str = ""
    api_key: str = ""
    model: str = ""


@app.get("/api/settings/llm")
def get_llm_settings() -> dict[str, Any]:
    """查看当前 LLM 接入状态；API Key 只返回掩码。"""
    return llm_public_status()


@app.put("/api/settings/llm")
def save_llm_settings(payload: LLMSettingsPayload) -> dict[str, Any]:
    """保存并启用用户填写的 API；保存后自动补齐缺失或失败的英文书中文版。"""
    try:
        base_url, model = validate_llm_fields(payload.base_url, payload.model)
    except LLMConfigError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    new_key = (payload.api_key or "").strip()
    if len(new_key) > 500:
        raise HTTPException(status_code=422, detail="API Key 过长（最多 500 个字符）")
    if any(ch.isspace() for ch in new_key):
        raise HTTPException(status_code=422, detail="API Key 中不能包含空白字符，请检查是否多复制了换行或空格")
    saved = read_saved_llm_config() or {}
    if not new_key:
        new_key = (saved.get("api_key") or "").strip()
    if not new_key:
        raise HTTPException(status_code=422, detail="请填写 API Key")
    now = now_iso()
    value = json.dumps(
        {"base_url": base_url, "api_key": new_key, "model": model, "updated_at": now},
        ensure_ascii=False,
    )
    conn = get_conn()
    try:
        with WRITE_LOCK:
            conn.execute(
                "INSERT INTO settings(key, value, updated_at) VALUES(?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (LLM_SETTINGS_KEY, value, now),
            )
            conn.commit()
    finally:
        conn.close()
    queued = 0
    if ensure_translation_worker():
        queued = requeue_untranslated(include_failed=True)
    log.info("LLM 接入已保存 · 接口 %s · 模型 %s · 新排队 %d 本", base_url, model, queued)
    status = llm_public_status()
    status["queued"] = queued
    return status


@app.delete("/api/settings/llm")
def clear_llm_settings() -> dict[str, Any]:
    """清除界面保存的配置，回退到环境变量（如有）；不影响已有中文版。"""
    conn = get_conn()
    try:
        with WRITE_LOCK:
            conn.execute("DELETE FROM settings WHERE key = ?", (LLM_SETTINGS_KEY,))
            conn.commit()
    finally:
        conn.close()
    log.info("LLM 接入配置已清除")
    return llm_public_status()


@app.post("/api/settings/llm/test")
def test_llm_settings(payload: LLMSettingsPayload) -> dict[str, Any]:
    """用表单当前值发一条极短请求，验证接口地址、密钥与模型。不会保存配置。"""
    try:
        base_url, model = validate_llm_fields(payload.base_url, payload.model)
    except LLMConfigError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    key = (payload.api_key or "").strip()
    if not key:
        saved = read_saved_llm_config() or {}
        key = (saved.get("api_key") or "").strip()
    if not key:
        # 只有在测试「环境变量里那套同名接口」时才借用环境变量密钥，避免把它发到陌生地址
        if ENV_TRANSLATE_API_KEY and base_url == ENV_TRANSLATE_BASE_URL:
            key = ENV_TRANSLATE_API_KEY
        else:
            raise HTTPException(status_code=422, detail="请填写 API Key")
    if len(key) > 500 or any(ch.isspace() for ch in key):
        raise HTTPException(status_code=422, detail="API Key 格式不正确")
    return test_llm_connection(base_url, key, model)


@app.post("/api/books", status_code=201)
def create_book(payload: BookPayload) -> dict[str, Any]:
    data = validate_book_payload(payload)
    now = now_iso()
    conn = get_conn()
    try:
        with WRITE_LOCK:
            catalog_no = next_catalog_no(conn)
            filename = vault_filename(catalog_no, data["title"])
            cur = conn.execute(
                """
                INSERT INTO books (catalog_no, title, type, shelf, summary, content, tags,
                                   source, source_path, source_hash, vault_file, favorite,
                                   read_count, word_count, created_at, updated_at, opened_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'manual', NULL, NULL, ?, 0, 0, ?, ?, ?, NULL)
                """,
                (
                    catalog_no, data["title"], data["type"], data["shelf"], data["summary"],
                    data["content"], json.dumps(data["tags"], ensure_ascii=False),
                    filename, data["word_count"], now, now,
                ),
            )
            book_id = cur.lastrowid
            should_enqueue = _apply_translation_after_write(conn, book_id, None, data["content"])
            conn.commit()
            if should_enqueue:
                enqueue_translation(book_id, content_digest(data["content"]))
            row = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
            book = row_to_book(row, with_content=True)
            new_file = sync_vault(None, book)
            if new_file != filename:
                conn.execute("UPDATE books SET vault_file = ? WHERE id = ?", (new_file, book_id))
                conn.commit()
                book["vault_file"] = new_file
    finally:
        conn.close()
    return book


@app.put("/api/books/{book_id}")
def update_book(book_id: int, payload: BookPayload) -> dict[str, Any]:
    data = validate_book_payload(payload)
    conn = get_conn()
    try:
        with WRITE_LOCK:
            old_row = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
            if not old_row:
                raise HTTPException(status_code=404, detail="这本书不在馆藏中，可能已被移出")
            old_data = row_to_book(old_row, with_content=True)
            now = now_iso()
            conn.execute(
                """
                UPDATE books SET title=?, type=?, shelf=?, summary=?, content=?, tags=?,
                                 word_count=?, updated_at=?
                WHERE id=?
                """,
                (
                    data["title"], data["type"], data["shelf"], data["summary"],
                    data["content"], json.dumps(data["tags"], ensure_ascii=False),
                    data["word_count"], now, book_id,
                ),
            )
            should_enqueue = _apply_translation_after_write(conn, book_id, old_row, data["content"])
            conn.commit()
            if should_enqueue:
                enqueue_translation(book_id, content_digest(data["content"]))
            row = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
            book = row_to_book(row, with_content=True)
            new_file = sync_vault(old_data, book)
            if new_file != row["vault_file"]:
                conn.execute("UPDATE books SET vault_file = ? WHERE id = ?", (new_file, book_id))
                conn.commit()
                book["vault_file"] = new_file
    finally:
        conn.close()
    return book


@app.delete("/api/books/{book_id}")
def delete_book(book_id: int) -> dict[str, Any]:
    conn = get_conn()
    try:
        with WRITE_LOCK:
            row = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="这本书不在馆藏中，可能已被移出")
            conn.execute("DELETE FROM books WHERE id = ?", (book_id,))
            conn.commit()
            _trash_file(row["vault_file"])
            return {"ok": True, "id": book_id, "title": row["title"], "catalog_no": row["catalog_no"]}
    finally:
        conn.close()


@app.patch("/api/books/{book_id}/favorite")
def set_favorite(book_id: int, payload: FavoritePayload) -> dict[str, Any]:
    conn = get_conn()
    try:
        with WRITE_LOCK:
            row = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="这本书不在馆藏中，可能已被移出")
            conn.execute(
                "UPDATE books SET favorite = ? WHERE id = ?",
                (1 if payload.favorite else 0, book_id),
            )
            conn.commit()
            old_data = row_to_book(row, with_content=True)
            new_row = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
            new_data = row_to_book(new_row, with_content=True)
            new_file = sync_vault(old_data, new_data)
            if new_file != new_row["vault_file"]:
                conn.execute("UPDATE books SET vault_file = ? WHERE id = ?", (new_file, book_id))
                conn.commit()
                new_data["vault_file"] = new_file
    finally:
        conn.close()
    return {"ok": True, "id": book_id, "favorite": payload.favorite}


@app.post("/api/import/files")
def import_files(payload: UploadPayload) -> dict[str, Any]:
    if not payload.files:
        raise HTTPException(status_code=422, detail="请选择至少一个 Markdown 或文本文件")
    if len(payload.files) > MAX_UPLOAD_FILES:
        raise HTTPException(status_code=422, detail=f"一次最多导入 {MAX_UPLOAD_FILES} 个文件，请分批选择")
    shelf = re.sub(r"\s+", " ", (payload.shelf or "").replace("\n", " ")).strip()[:40] or IMPORT_SHELF
    total_bytes = 0
    for f in payload.files:
        if f.content_b64:
            total_bytes += (len(f.content_b64) * 3) // 4
        else:
            total_bytes += len((f.content or "").encode("utf-8", errors="replace"))
    if total_bytes > MAX_TOTAL_UPLOAD_BYTES:
        raise HTTPException(status_code=422, detail="本次文件合计超过 8 MB，请分批导入")

    result: dict[str, Any] = {
        "added": 0, "updated": 0, "unchanged": 0, "skipped": 0,
        "skipped_files": [], "shelf": shelf,
    }
    conn = get_conn()
    try:
        with WRITE_LOCK:
            for item in payload.files:
                display_name = item.path or item.name or "未命名"
                rel_path = _safe_rel_path(item.path, item.name)
                if item.content_b64:
                    try:
                        raw_bytes = base64.b64decode(item.content_b64, validate=False)
                    except Exception:
                        result["skipped"] += 1
                        result["skipped_files"].append(f"{display_name}（文件内容无法解码）")
                        continue
                    content = decode_bytes(raw_bytes)
                else:
                    content = item.content or ""
                    raw_bytes = content.encode("utf-8", errors="replace")
                byte_len = len(raw_bytes)
                if not content.strip() or byte_len > MAX_FILE_BYTES:
                    result["skipped"] += 1
                    reason = "空文件" if not content.strip() else "超过 600 KB"
                    result["skipped_files"].append(f"{display_name}（{reason}）")
                    continue
                lower = rel_path.lower()
                if not lower.endswith(ALLOWED_UPLOAD_EXT):
                    result["skipped"] += 1
                    result["skipped_files"].append(f"{display_name}（不支持的文件类型）")
                    continue
                source_path = f"upload://{shelf}/{rel_path}"
                status, _ = upsert_import(conn, source_path, content, shelf)
                result[status] = result.get(status, 0) + 1
    finally:
        conn.close()
    return result


@app.post("/api/import/scan")
def import_scan(payload: ScanPayload) -> dict[str, Any]:
    with WRITE_LOCK:
        return scan_local_directory(payload.path, payload.shelf)


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


if __name__ == "__main__":
    import uvicorn

    if "--open" in sys.argv:
        import webbrowser
        threading.Timer(1.1, lambda: webbrowser.open(f"http://127.0.0.1:{PORT}")).start()
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="info")
