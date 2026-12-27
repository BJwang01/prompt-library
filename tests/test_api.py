# -*- coding: utf-8 -*-
"""Prompt 图书馆 接口冒烟测试（仅用标准库）。

启动一个隔离的临时实例（随机端口 + 临时数据目录），依次验证：
  - 首次启动为空库，测试自建中性夹具后的 vault 同步
  - 搜索、筛选、排序、取阅计数
  - 新增 / 修订 / 收藏 / 移出，以及 vault 文件改名与回收
  - 上传导入（GBK 编码、frontmatter、类型推断、去重、更新）
  - 本机目录扫描（严格分类、跳过规则、重复扫描、更新同步）
  - 路径安全校验

运行：python tests/test_api.py
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHECKS = 0


class StubTranslateHandler(BaseHTTPRequestHandler):
    """本地桩翻译服务：模拟 OpenAI 兼容的 /chat/completions，用于隔离测试。"""

    calls: list[dict] = []

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        messages = body.get("messages", [])
        system = next((m.get("content", "") for m in messages if m.get("role") == "system"), "")
        user = next((m.get("content", "") for m in messages if m.get("role") == "user"), "")
        auth = self.headers.get("Authorization", "")
        StubTranslateHandler.calls.append(
            {"system": system, "user": user, "model": body.get("model"), "auth": auth}
        )
        if auth.endswith("bad-key"):
            payload = json.dumps({"error": {"message": "invalid api key"}}).encode("utf-8")
            self.send_response(401)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        if "TRIGGER_FAIL" in user:
            payload = json.dumps({"error": {"message": "stub upstream exploded"}}).encode("utf-8")
            self.send_response(500)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        placeholders = re.findall(r"\[\[KEEP_\d+\]\]", user)
        content = "这是桩翻译的中文结果：请认真按以下步骤执行。"
        if "connectivity check" in system:
            content = "OK"
        elif placeholders:
            content += "\n" + "\n".join(placeholders)
        payload = json.dumps({
            "id": "stub-1",
            "model": "stub-translator",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
        }, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        return


def start_stub_translator() -> tuple[ThreadingHTTPServer, str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), StubTranslateHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/v1"


def check(cond: bool, message: str) -> None:
    global CHECKS
    CHECKS += 1
    if not cond:
        raise AssertionError(message)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Client:
    def __init__(self, base: str):
        self.base = base

    def raw(self, method: str, path: str, body=None, raw_body: bytes | None = None):
        data = raw_body
        headers = {}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=20) as res:
                payload = res.read()
                ctype = res.headers.get("content-type", "")
                parsed = json.loads(payload.decode("utf-8")) if "json" in ctype else payload
                return res.status, parsed, res.headers
        except urllib.error.HTTPError as exc:
            payload = exc.read()
            try:
                parsed = json.loads(payload.decode("utf-8"))
            except Exception:
                parsed = payload.decode("utf-8", errors="replace")
            return exc.code, parsed, exc.headers

    def json(self, method: str, path: str, body=None, expect: int = 200):
        status, data, _ = self.raw(method, path, body)
        check(status == expect, f"{method} {path} 期望 {expect}，实际 {status}：{data}")
        return data

    def text(self, path: str) -> tuple[int, str]:
        status, data, _ = self.raw("GET", path)
        if isinstance(data, bytes):
            return status, data.decode("utf-8", errors="replace")
        return status, json.dumps(data, ensure_ascii=False)


def wait_ready(base: str, proc: subprocess.Popen, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            err = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
            raise RuntimeError(f"测试服务提前退出（{proc.returncode}）：\n{err}")
        try:
            with urllib.request.urlopen(base + "/api/health", timeout=1) as res:
                if res.status == 200:
                    return
        except Exception:
            time.sleep(0.15)
    raise RuntimeError("测试服务启动超时")


def vault_files(vault: Path) -> list[Path]:
    return sorted(p for p in vault.glob("*.md"))


def trash_files(vault: Path) -> list[Path]:
    trash = vault / ".trash"
    return sorted(trash.glob("*")) if trash.exists() else []


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


FILLER = "先读材料，再列要点；每条结论都要有出处，避免凭印象作答。拆解任务时把步骤写到可检查，给出验证方式与边界说明。"


def create_fixtures(c: "Client") -> list[dict]:
    """测试用中性夹具（应用本身不再内置任何示例藏书）。"""
    specs = [
        ("示例技能：流程清单", "skill", "把一件事拆成可检查的步骤。", ["示例", "技能", "流程"], "## 步骤\n\n"),
        ("示例提示词：方案评审", "prompt", "评审方案时先看证据再下结论。", ["示例", "提示词", "评审"], "## 检查顺序\n\n先核对证据，再列出风险与代价。\n\n"),
        ("示例提示词：会议纪要", "prompt", "把讨论整理成结论与待办。", ["示例", "提示词", "纪要"], "## 输出\n\n"),
        ("示例技能：文档校对", "skill", "校对错别字、语序与格式。", ["示例", "技能", "校对"], "## 步骤\n\n"),
        ("示例提示词：任务拆解", "prompt", "把大任务拆成可验证的小步骤。", ["示例", "提示词", "拆解"], "## 步骤\n\n"),
        ("示例技能：证据审计", "skill", "逐条核对结论是否有证据支撑。", ["示例", "技能", "审计"], "## 步骤\n\n逐条核对结论是否有证据支撑，识别防伪造的表述。\n\n"),
        ("示例提示词：结论摘要", "prompt", "用三句话概括结论、证据与下一步。", ["示例", "提示词", "摘要"], "## 输出\n\n"),
        ("示例技能：发布检查", "skill", "上线前逐项确认清单。", ["示例", "技能", "检查"], "## 检查项\n\n"),
    ]
    books = []
    for title, btype, summary, tags, head in specs:
        content = "# " + title + "\n\n" + head + (FILLER * 7)
        b = c.json("POST", "/api/books", {
            "title": title, "type": btype, "shelf": "示例书架",
            "summary": summary, "tags": tags, "content": content,
        }, expect=201)
        books.append(b)
    for idx in (0, 2, 4, 6):
        c.json("PATCH", f"/api/books/{books[idx]['id']}/favorite", {"favorite": True})
    return books


def run() -> None:
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    tmp = Path(tempfile.mkdtemp(prefix="folio-test-"))
    stub_server, stub_url = start_stub_translator()
    env = os.environ.copy()
    env.pop("DEEPSEEK_API_KEY", None)
    env.pop("DEEPSEEK-API-KEY", None)
    env.pop("DEEPSEEK_BASE_URL", None)
    env.update({
        "FOLIO_PORT": str(port),
        "FOLIO_DATA_DIR": str(tmp / "data"),
        "FOLIO_AUTO_TRANSLATE": "0",
        "FOLIO_TRANSLATE_BASE_URL": stub_url,
        "FOLIO_TRANSLATE_API_KEY": "stub-key",
        "FOLIO_TRANSLATE_MODEL": "stub-translator",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
    })
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "app.py")],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    auto_proc_ref: list[subprocess.Popen | None] = [None]
    extra_procs: list[subprocess.Popen] = []
    try:
        wait_ready(base, proc)
        c = Client(base)
        vault = tmp / "data" / "vault"

        # ---------- 1. 首次启动：空馆藏 ----------
        health = c.json("GET", "/api/health")
        check(health.get("ok") is True, "健康检查失败")
        meta = c.json("GET", "/api/meta")
        stats = meta["stats"]
        check(stats["total"] == 0 and stats["prompts"] == 0 and stats["skills"] == 0, f"新库应为空：{stats}")
        check(stats["shelves"] == 0 and meta["shelves"] == [], "新库不应自带书架")
        check(len(vault_files(vault)) == 0, f"新库 vault 应为空，实际 {len(vault_files(vault))}")

        status, html = c.text("/")
        check(status == 200 and "Prompt 图书馆" in html and "/static/app.js" in html, "首页静态页面异常")
        for asset in ("/static/styles.css", "/static/app.js", "/static/markdown.js"):
            st, body, asset_headers = c.raw("GET", asset)
            check(st == 200 and len(body) > 1000, f"静态资源 {asset} 异常")
            check("no-cache" in asset_headers.get("cache-control", ""), f"静态资源 {asset} 必须回源校验，避免更新后浏览器仍用旧脚本")
        _, _, headers = c.raw("GET", "/api/meta")
        check("no-store" in headers.get("cache-control", ""), "API 应禁用缓存")

        # 测试夹具：由测试自己创建 8 本中性示例书（应用本身不再内置示例数据）
        fixtures = create_fixtures(c)
        check(len(fixtures) == 8 and [b["catalog_no"] for b in fixtures] == [f"F-{i:04d}" for i in range(1, 9)], "夹具馆藏号异常")
        meta = c.json("GET", "/api/meta")
        stats = meta["stats"]
        check(stats["total"] == 8, f"夹具馆藏应为 8 本，实际 {stats['total']}")
        check(stats["prompts"] == 4 and stats["skills"] == 4, "夹具类型分布应为 4+4")
        check(stats["favorites"] == 4, "夹具收藏应为 4")
        check(stats["words"] > 3000, f"夹具字数统计异常：{stats['words']}")
        check(len(meta["shelves"]) == 1 and meta["shelves"][0]["name"] == "示例书架", "夹具书架缺失")
        check(len(vault_files(vault)) == 8, f"vault 应有 8 份 Markdown，实际 {len(vault_files(vault))}")
        first_md = (vault / vault_files(vault)[0].name).read_text(encoding="utf-8")
        check(first_md.startswith("---\n") and "catalog_no: F-0001" in first_md, "vault 文件缺少 frontmatter")

        # ---------- 2. 列表、搜索与筛选 ----------
        all_books = c.json("GET", "/api/books")
        check(all_books["total"] == 8, "默认列表数量应为 8")
        check("content" not in all_books["items"][0], "列表接口不应返回正文")
        check([b["catalog_no"] for b in all_books["items"]] == [f"F-{i:04d}" for i in range(1, 9)], "馆藏号顺序异常")

        found = c.json("GET", "/api/books?q=" + urllib.parse.quote("检查顺序"))
        check(found["total"] >= 1 and any(b["catalog_no"] == "F-0002" for b in found["items"]), "正文/简介搜索「检查顺序」未命中 F-0002")
        found = c.json("GET", "/api/books?q=" + urllib.parse.quote("防伪造"))
        check(found["total"] == 1 and found["items"][0]["catalog_no"] == "F-0006", "正文搜索「防伪造」应只命中 F-0006")
        found = c.json("GET", "/api/books?q=" + urllib.parse.quote("不存在的关键词xyz"))
        check(found["total"] == 0, "无结果搜索应返回 0")
        found = c.json("GET", "/api/books?q=" + urllib.parse.quote("100%"))
        check(found["total"] == 0, "LIKE 通配符应被转义")

        check(c.json("GET", "/api/books?type=prompt")["total"] == 4, "type=prompt 应为 4")
        check(c.json("GET", "/api/books?type=skill")["total"] == 4, "type=skill 应为 4")
        check(c.json("GET", "/api/books?favorite=1")["total"] == 4, "favorite=1 应为 4")
        check(c.json("GET", "/api/books?shelf=" + urllib.parse.quote("示例书架"))["total"] == 8, "书架筛选异常")
        check(c.json("GET", "/api/books?shelf=no-such")["total"] == 0, "不存在的书架应返回 0")
        sorted_title = c.json("GET", "/api/books?sort=title")["items"]
        check(len(sorted_title) == 8, "按书名排序数量异常")

        # ---------- 3. 取阅计数 ----------
        before = next(b for b in all_books["items"] if b["catalog_no"] == "F-0002")
        detail = c.json("GET", "/api/books/2")
        check(detail["catalog_no"] == "F-0002" and "## 检查顺序" in detail["content"], "取阅详情缺少正文")
        check(detail["read_count"] == before["read_count"] + 1, "取阅后 read_count 未递增")
        check(detail["opened_at"] is not None, "取阅后 opened_at 应更新")
        fav_sorted = c.json("GET", "/api/books?sort=opened")["items"]
        check(fav_sorted[0]["catalog_no"] == "F-0002", "按最近阅读排序应把 F-0002 排到最前")
        check(c.raw("GET", "/api/books/99999")[0] == 404, "不存在的书应返回 404")

        # ---------- 4. 校验 ----------
        check(c.raw("POST", "/api/books", {"title": "", "content": "x"})[0] == 422, "空书名应返回 422")
        check(c.raw("POST", "/api/books", {"title": "只有标题", "content": "   "})[0] == 422, "空正文应返回 422")
        check(c.raw("POST", "/api/books", {"title": "x", "type": "other", "content": "x"})[0] == 422, "非法类型应返回 422")
        check(c.raw("POST", "/api/books", {"title": "长" * 121, "content": "x"})[0] == 422, "超长书名应返回 422")

        # ---------- 5. 新增 / 修订 / 收藏 / 移出 ----------
        created = c.json("POST", "/api/books", {
            "title": "测试馆藏：发布流程检查",
            "type": "skill",
            "shelf": "测试书架",
            "summary": "用于验证创建流程。",
            "tags": "测试, 标签,，验证",
            "content": "## 适用场景\n\n验证创建流程。\n\n```python\nprint('hi')\n```\n",
        }, expect=201)
        cid = created["id"]
        check(created["catalog_no"] == "F-0009", f"新书应为 F-0009，实际 {created['catalog_no']}")
        check(created["tags"] == ["测试", "标签", "验证"], f"标签归一化异常：{created['tags']}")
        check(created["source"] == "manual" and created["word_count"] > 0, "新书字段异常")
        check(created["vault_file"].startswith("F-0009-"), "新书 vault 文件名异常")
        new_md = vault / created["vault_file"]
        check(new_md.exists() and "catalog_no: F-0009" in new_md.read_text(encoding="utf-8"), "新书未写入 vault")

        meta = c.json("GET", "/api/meta")
        check(meta["stats"]["total"] == 9 and meta["stats"]["shelves"] == 2, "新增后统计异常")
        shelf_row = next(s for s in meta["shelves"] if s["name"] == "测试书架")
        check(shelf_row["count"] == 1 and shelf_row["skill_count"] == 1, "新书架统计异常")
        check(c.json("GET", "/api/books?shelf=" + urllib.parse.quote("测试书架"))["total"] == 1, "新书架筛选异常")
        hit = c.json("GET", "/api/books?q=" + urllib.parse.quote("print('hi')"))
        check(hit["total"] == 1 and hit["items"][0]["catalog_no"] == "F-0009", "正文搜索未命中新书")

        updated = c.json("PUT", f"/api/books/{cid}", {
            "title": "测试馆藏：发布流程检查（修订）",
            "type": "prompt",
            "shelf": "第二书架",
            "summary": "修订后的简介。",
            "tags": ["修订", "测试"],
            "content": "# 测试馆藏\n\n## 修订正文\n\n新的正文内容。\n",
        })
        check(updated["catalog_no"] == "F-0009", "修订不应改变馆藏号")
        check(updated["title"].endswith("（修订）") and updated["type"] == "prompt", "修订字段未生效")
        check(updated["vault_file"].startswith("F-0009-") and (vault / updated["vault_file"]).exists(), "修订后 vault 文件缺失")
        check(not new_md.exists(), "改名后旧 vault 文件应被移走")
        check(any(p.name.endswith(new_md.name) for p in trash_files(vault)), "旧 vault 副本应进入 .trash")
        meta = c.json("GET", "/api/meta")
        check(meta["stats"]["total"] == 9 and meta["stats"]["prompts"] == 5 and meta["stats"]["skills"] == 4, "修订类型后统计异常")
        check(not any(s["name"] == "测试书架" for s in meta["shelves"]), "清空后的书架不应保留")
        check(any(s["name"] == "第二书架" and s["count"] == 1 for s in meta["shelves"]), "新书架未出现")

        fav = c.json("PATCH", f"/api/books/{cid}/favorite", {"favorite": True})
        check(fav["favorite"] is True and c.json("GET", "/api/meta")["stats"]["favorites"] == 5, "收藏计数异常")
        c.json("PATCH", f"/api/books/{cid}/favorite", {"favorite": False})
        check(c.json("GET", "/api/meta")["stats"]["favorites"] == 4, "取消收藏后计数异常")
        check(c.raw("PATCH", "/api/books/99999/favorite", {"favorite": True})[0] == 404, "收藏不存在的书应返回 404")

        deleted = c.json("DELETE", f"/api/books/{cid}")
        check(deleted["ok"] is True and deleted["catalog_no"] == "F-0009", "删除返回异常")
        check(c.raw("GET", f"/api/books/{cid}")[0] == 404, "删除后仍可读取")
        meta = c.json("GET", "/api/meta")
        check(meta["stats"]["total"] == 8 and meta["stats"]["shelves"] == 1, "删除后统计异常")
        new_path = vault / updated["vault_file"]
        check(not new_path.exists(), "移出馆藏后 vault 中不应保留副本")
        check(any(p.name.endswith(new_path.name) for p in trash_files(vault)), "移出的 vault 副本应进入 .trash")
        check(c.raw("DELETE", f"/api/books/{cid}")[0] == 404, "重复删除应返回 404")

        # ---------- 6. 上传导入 ----------
        gbk_skill = (
            "---\nname: demo-skill\ntitle: 演示技能：测试夹具\ndescription: 用于验证 GBK 编码与 frontmatter 解析。\n"
            "tags: [测试, 夹具, skill]\n---\n# 演示技能\n\n## 步骤\n\n1. 先读文件。\n2. 再改内容。\n"
        ).encode("gbk")
        prompt1 = "# 代码审查清单\n\n用于检查边界条件。\n\n- [ ] 空输入\n- [ ] 超长输入\n"
        prompt2 = "---\ntitle: \"带引号的标题\"\ntags:\n  - 发布\n  - 检查\n---\n\n请按步骤检查发布清单。\n"
        upload_payload = {
            "shelf": "上传测试",
            "files": [
                {"path": "my-skills/demo/SKILL.md", "name": "SKILL.md", "content_b64": b64(gbk_skill)},
                {"path": "project-a/prompts/review.md", "name": "review.md", "content": prompt1},
                {"path": "project-b/my.prompt.md", "name": "my.prompt.md", "content": prompt2},
                {"path": "x/bad.py", "name": "bad.py", "content": "print(1)"},
                {"path": "x/empty.md", "name": "empty.md", "content": "  \n"},
                {"path": "x/huge.md", "name": "huge.md", "content": "a" * (601 * 1024)},
            ],
        }
        res = c.json("POST", "/api/import/files", upload_payload)
        check(res["added"] == 3 and res["updated"] == 0 and res["unchanged"] == 0, f"上传计数异常：{res}")
        check(res["skipped"] == 3, f"应跳过 3 个文件，实际 {res['skipped']}")
        shelf_books = c.json("GET", "/api/books?shelf=" + urllib.parse.quote("上传测试"))["items"]
        check(len(shelf_books) == 3, "上传书架应有 3 本")
        by_title = {b["title"]: b for b in shelf_books}
        check("演示技能：测试夹具" in by_title, f"GBK SKILL 标题解析失败：{list(by_title)}")
        skill_book = by_title["演示技能：测试夹具"]
        check(skill_book["type"] == "skill" and skill_book["tags"] == ["测试", "夹具", "skill"], "SKILL 类型或标签推断异常")
        check("GBK 编码" in skill_book["summary"], f"GBK 简介解析异常：{skill_book['summary']}")
        check(skill_book["source"] == "file" and skill_book["source_path"] == "upload://上传测试/my-skills/demo/SKILL.md", "上传来源记录异常")
        check("代码审查清单" in by_title and by_title["代码审查清单"]["type"] == "prompt", "prompts 目录类型推断异常")
        check("带引号的标题" in by_title and by_title["带引号的标题"]["tags"] == ["发布", "检查"], "frontmatter 列表解析异常")
        review_id = by_title["代码审查清单"]["id"]
        review_cat = by_title["代码审查清单"]["catalog_no"]
        review_vault = vault / by_title["代码审查清单"]["vault_file"]
        check(review_vault.exists() and "代码审查清单" in review_vault.read_text(encoding="utf-8"), "上传副本未写入 vault")
        check("## 删除\n" not in (vault / skill_book["vault_file"]).read_text(encoding="utf-8"), "vault 内容异常")

        # 重复上传：不应重复上架
        res = c.json("POST", "/api/import/files", upload_payload)
        check(res["added"] == 0 and res["updated"] == 0 and res["unchanged"] == 3 and res["skipped"] == 3, f"重复上传计数异常：{res}")
        check(c.json("GET", "/api/meta")["stats"]["total"] == 11, "重复上传后总数应保持 11")

        # 收藏后修改源内容再上传：更新正文但保留馆藏号、书架与收藏
        c.json("PATCH", f"/api/books/{review_id}/favorite", {"favorite": True})
        changed_prompt = "# 代码审查清单（新版）\n\n用于检查边界条件与并发安全。\n"
        res = c.json("POST", "/api/import/files", {
            "shelf": "上传测试",
            "files": [{"path": "project-a/prompts/review.md", "name": "review.md", "content": changed_prompt}],
        })
        check(res["updated"] == 1 and res["added"] == 0, f"更新上传计数异常：{res}")
        refreshed = c.json("GET", f"/api/books/{review_id}")
        check(refreshed["catalog_no"] == review_cat and refreshed["title"] == "代码审查清单（新版）", "更新上传后标题或馆藏号异常")
        check(refreshed["favorite"] is True and refreshed["shelf"] == "上传测试", "更新上传不应覆盖收藏或书架")
        check("并发安全" in refreshed["content"], "更新内容未写入数据库")
        review_vault_after = vault / refreshed["vault_file"]
        check(refreshed["vault_file"] != by_title["代码审查清单"]["vault_file"], "标题变更后 vault 文件名应同步变化")
        check(review_vault_after.exists() and "并发安全" in review_vault_after.read_text(encoding="utf-8"), "更新内容未写入 vault")
        check(not review_vault.exists(), "旧 vault 副本应被移入 .trash")
        check(c.raw("POST", "/api/import/files", {"files": []})[0] == 422, "空上传应返回 422")

        # 同一路径上传到另一座书架：视为另一份副本，不影响原书
        res = c.json("POST", "/api/import/files", {
            "shelf": "副本书架",
            "files": [{"path": "project-a/prompts/review.md", "name": "review.md", "content": changed_prompt}],
        })
        check(res["added"] == 1 and res["updated"] == 0, f"不同书架应新建副本：{res}")
        copy_book = c.json("GET", "/api/books?shelf=" + urllib.parse.quote("副本书架"))["items"][0]
        copy_id = copy_book["id"]
        check(copy_book["catalog_no"] != review_cat, "副本应有独立的馆藏号")
        c.json("DELETE", f"/api/books/{copy_id}")
        check(c.json("GET", "/api/meta")["stats"]["total"] == 11, "删除副本后总数应回到 11")

        # ---------- 7. 本机目录扫描 ----------
        scan_root = tmp / "scan-project"
        files = {
            "skills/alpha/SKILL.md": "# Alpha 技能\n\n## 用途\n\n第一个技能。\n",
            "skills/alpha/README.md": "# 说明\n\n不应被收录。\n",
            "skills/alpha/references/guide.md": "# 参考资料\n\n不应被收录。\n",
            "skills/beta.md": "# Beta 平面技能\n\n直接放在 skills 目录下的技能。\n",
            "prompts/daily.md": "# 每日提示词\n\n每天使用的提示词。\n",
            "prompts/nested/weekly.prompt.md": "---\ndescription: 每周汇总。\n---\n\n每周汇总正文。\n",
            "prompts/nested/notes.txt": "不是 Markdown。\n",
            "docs/readme.md": "# 项目说明\n\n不应被收录。\n",
            "node_modules/pkg/prompts/ignored.md": "# 依赖目录\n\n不应被收录。\n",
            ".workbuddy/skills/gamma/SKILL.md": "# Gamma 技能\n\n隐藏目录里的技能。\n",
            "prompts/empty.md": "   \n",
            "prompts/huge.md": "x" * (601 * 1024),
        }
        for rel, text in files.items():
            target = scan_root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")

        res = c.json("POST", "/api/import/scan", {"path": str(scan_root), "shelf": "扫描测试"})
        check(res["candidates"] == 7, f"扫描候选应为 7，实际 {res['candidates']}（{res}）")
        check(res["added"] == 5 and res["updated"] == 0 and res["unchanged"] == 0, f"扫描新增计数异常：{res}")
        check(res["skipped"] == 2, f"扫描应跳过空文件与超大文件 2 个，实际 {res['skipped']}")
        scan_books = c.json("GET", "/api/books?shelf=" + urllib.parse.quote("扫描测试"))["items"]
        check(len(scan_books) == 5, f"扫描书架应有 5 本，实际 {[b['title'] for b in scan_books]}")
        scan_by_title = {b["title"]: b for b in scan_books}
        expected = {
            "Alpha 技能": "skill",
            "Beta 平面技能": "skill",
            "Gamma 技能": "skill",
            "每日提示词": "prompt",
            "每周汇总。": "prompt",  # title 缺省时取第一个 H1 失败则取 frontmatter；见下方断言
        }
        check("Alpha 技能" in scan_by_title and scan_by_title["Alpha 技能"]["type"] == "skill", "Alpha 技能分类异常")
        check("Beta 平面技能" in scan_by_title and scan_by_title["Beta 平面技能"]["type"] == "skill", "skills 顶层 Markdown 分类异常")
        check("Gamma 技能" in scan_by_title and scan_by_title["Gamma 技能"]["type"] == "skill", ".workbuddy 隐藏目录未扫描")
        check("每日提示词" in scan_by_title and scan_by_title["每日提示词"]["type"] == "prompt", "prompts 目录分类异常")
        weekly = [b for b in scan_books if b["summary"] == "每周汇总。"]
        check(len(weekly) == 1 and weekly[0]["type"] == "prompt", "prompt.md 扩展名或 frontmatter 解析异常")
        check(not any("参考" in b["title"] or "说明" in b["title"] or "依赖" in b["title"] for b in scan_books), "扫描误收了 README / 参考资料 / 依赖目录")
        check(weekly[0]["title"] == "weekly", f"无 title/description 的 prompt.md 书名应回退为文件名，实际 {weekly[0]['title']}")
        check(all(b["source"] == "file" and b["source_path"].startswith("file://") for b in scan_books), "扫描来源字段异常")
        alpha = scan_by_title["Alpha 技能"]
        check("SKILL.md" in alpha["source_path"].replace("\\", "/"), "SKILL.md 来源路径异常")

        # 重复扫描
        res = c.json("POST", "/api/import/scan", {"path": str(scan_root), "shelf": "扫描测试"})
        check(res["added"] == 0 and res["updated"] == 0 and res["unchanged"] == 5 and res["skipped"] == 2, f"重复扫描计数异常：{res}")
        check(c.json("GET", "/api/meta")["stats"]["total"] == 16, "重复扫描后总数应保持 16")

        # 收藏后修改源文件再扫描：更新但保留收藏与书架
        c.json("PATCH", f"/api/books/{alpha['id']}/favorite", {"favorite": True})
        (scan_root / "skills/alpha/SKILL.md").write_text("# Alpha 技能\n\n## 用途\n\n更新后的内容。\n", encoding="utf-8")
        res = c.json("POST", "/api/import/scan", {"path": str(scan_root), "shelf": "换了书架"})
        check(res["updated"] == 1 and res["unchanged"] == 4 and res["added"] == 0, f"修改后扫描计数异常：{res}")
        alpha_after = c.json("GET", f"/api/books/{alpha['id']}")
        check("更新后的内容" in alpha_after["content"] and alpha_after["favorite"] is True and alpha_after["shelf"] == "扫描测试", "扫描更新未保留收藏/书架")
        check(any(p.name.startswith(alpha_after["catalog_no"]) and "更新后的内容" in p.read_text(encoding="utf-8") for p in vault_files(vault)), "扫描更新未同步 vault")
        check(not any(s["name"] == "换了书架" for s in c.json("GET", "/api/meta")["shelves"]), "纯更新扫描不应创建空书架")

        # 路径安全与错误处理
        status, data, _ = c.raw("POST", "/api/import/scan", {"path": str(tmp / "not-exist"), "shelf": "x"})
        check(status == 422 and "不存在" in str(data), "不存在的目录应返回 422 中文提示")
        status, data, _ = c.raw("POST", "/api/import/scan", {"path": str(Path.home()), "shelf": "x"})
        check(status == 422, "直接扫描用户主目录应被拒绝")
        status, data, _ = c.raw("POST", "/api/import/scan", {"path": "", "shelf": "x"})
        check(status == 422, "空路径应返回 422")
        check(c.raw("GET", "/api/books/99999")[0] == 404, "最终 404 检查失败")

        # ---------- 8. 自动翻译：关闭后台线程时的同步路径（本地桩服务） ----------
        StubTranslateHandler.calls.clear()
        prompt_content = (
            "> 中文说明，保留不改。\n\n## 提示词原文\n\n````text\n<do_the_thing>\n"
            "Always inspect the real files before answering. Never guess about code you have not opened. "
            "Think step by step.\n</do_the_thing>\n````\n\n## 用法说明\n\n这是中文用法说明，应保持原样。\n"
        )
        prompt_book = c.json("POST", "/api/books", {
            "title": "英文提示词：翻译测试", "type": "prompt", "shelf": "翻译测试",
            "summary": "验证自动翻译。", "tags": ["翻译"], "content": prompt_content,
        }, expect=201)
        pid = prompt_book["id"]
        check(prompt_book["zh_status"] == "none" and prompt_book["translatable"] is True, "自动线程关闭时英文新书应为 none 且可翻译")
        check(prompt_book.get("zh_content", "") == "", "新书不应凭空带有中文版")
        check(len(StubTranslateHandler.calls) == 0, "关闭自动线程时创建新书不应调用翻译服务")

        translated = c.json("POST", f"/api/books/{pid}/translate")
        check(translated["zh_status"] == "done" and translated["zh_model"] == "stub-translator", f"同步翻译状态异常：{translated['zh_status']} {translated['zh_model']}")
        zh = translated["zh_content"]
        check("这是桩翻译的中文结果" in zh, "翻译结果未写入 zh_content")
        check("<do_the_thing>" in zh and "</do_the_thing>" in zh and "````text" in zh, "翻译后 XML 标签或代码块包裹丢失")
        check("Always inspect the real files" not in zh, "英文提示词原文未被替换")
        check("## 用法说明" in zh and "这是中文用法说明，应保持原样。" in zh, "中文元信息与用法说明不应被改动")
        check(len(StubTranslateHandler.calls) >= 1 and "senior technical translator localizing agent prompts" in StubTranslateHandler.calls[-1]["system"], "提示词翻译未使用专用系统提示")
        check(StubTranslateHandler.calls[-1]["model"] == "stub-translator", "翻译请求未使用配置的模型")

        before_list = next(b for b in c.json("GET", "/api/books")["items"] if b["id"] == pid)
        peek = c.json("GET", f"/api/books/{pid}/peek")
        check(peek["zh_content"] == zh and peek["read_count"] == before_list["read_count"], "peek 应返回中文版且不增加取阅次数")
        check(c.json("GET", f"/api/books/{pid}/edit")["content"] == peek["content"], "edit 接口应返回完整原文")
        check(peek["content"] == prompt_content.strip("\n"), "保存后的原文不应被改写")
        hit_zh = c.json("GET", "/api/books?q=" + urllib.parse.quote("桩翻译的中文结果"))
        check(hit_zh["total"] == 1 and hit_zh["items"][0]["id"] == pid, "搜索应命中中文版正文")

        meta_edit = c.json("PUT", f"/api/books/{pid}", {
            "title": "英文提示词：翻译测试（改标题）", "type": "prompt", "shelf": "翻译测试",
            "summary": "只改简介。", "tags": ["翻译", "改标题"], "content": prompt_content,
        })
        check(meta_edit["zh_status"] == "done" and meta_edit["zh_content"] == zh, "只改元数据时不应丢弃中文版")

        changed_prompt = prompt_content.replace(
            "Always inspect the real files before answering. Never guess about code you have not opened. Think step by step.",
            "Read every relevant file first, then verify the real output before claiming anything works. Be empirical and show the evidence.",
        )
        after_edit = c.json("PUT", f"/api/books/{pid}", {
            "title": "英文提示词：翻译测试（改标题）", "type": "prompt", "shelf": "翻译测试",
            "summary": "改了正文。", "tags": ["翻译"], "content": changed_prompt,
        })
        check(after_edit["zh_status"] == "none" and after_edit["zh_content"] == "", "改正文后旧中文版应失效")
        check(after_edit["translatable"] is True, "改正文后仍应可翻译")
        translated2 = c.json("POST", f"/api/books/{pid}/translate")
        check(translated2["zh_status"] == "done" and "这是桩翻译的中文结果" in translated2["zh_content"], "修改正文后重新翻译失败")

        # 技能：带 frontmatter 的英文 SKILL.md，翻译正文并原样保留代码块
        skill_content = (
            "---\nname: translation-fixture\ndescription: Fixture skill for translation tests.\n---\n\n"
            "# Translation fixture\n\n## Steps\n\nRead the files carefully before making any changes. "
            "Then verify the real output and show evidence.\n\n```bash\necho \"hello\"\n```\n\n- Keep this list structure.\n"
        )
        skill_book = c.json("POST", "/api/books", {
            "title": "英文技能：翻译测试", "type": "skill", "shelf": "翻译测试",
            "summary": "技能翻译。", "tags": ["翻译"], "content": skill_content,
        }, expect=201)
        sid = skill_book["id"]
        check(skill_book["translatable"] is True and skill_book["zh_status"] == "none", "英文技能应被识别为可翻译")
        sk_zh = c.json("POST", f"/api/books/{sid}/translate")
        check(sk_zh["zh_status"] == "done" and "这是桩翻译的中文结果" in sk_zh["zh_content"], "技能同步翻译失败")
        check("```bash\necho \"hello\"\n```" in sk_zh["zh_content"], "技能代码块应在翻译后原样保留")
        check(not sk_zh["zh_content"].lstrip().startswith("---"), "中文版技能不应包含 YAML frontmatter")
        check("senior software-engineering translator" in StubTranslateHandler.calls[-1]["system"], "技能翻译未使用文档系统提示")

        # 翻译失败路径：桩服务返回 500，记录 failed 与错误信息
        fail_content = (
            "---\nname: fail-fixture\n---\n\n# Fail fixture\n\nThis English body asks the translator to fail on purpose. "
            "TRIGGER_FAIL appears here as a token, while the rest of this paragraph is long enough to look like English prose "
            "so the language detector accepts this skill for translation.\n"
        )
        fail_book = c.json("POST", "/api/books", {
            "title": "英文技能：翻译失败测试", "type": "skill", "shelf": "翻译测试",
            "summary": "失败路径。", "tags": ["翻译"], "content": fail_content,
        }, expect=201)
        status, data, _ = c.raw("POST", f"/api/books/{fail_book['id']}/translate")
        check(status == 502 and "自动翻译失败" in str(data), f"翻译服务失败应返回 502 中文提示：{status} {data}")
        failed = c.json("GET", f"/api/books/{fail_book['id']}/peek")
        check(failed["zh_status"] == "failed" and failed["zh_error"] != "" and failed["zh_content"] == "", "失败后应记录 failed 与错误信息")

        seed_book = c.json("GET", "/api/books/1")
        check(seed_book["translatable"] is False and seed_book["zh_status"] == "none", "中文夹具书不应被识别为可翻译")
        check(c.raw("POST", "/api/books/1/translate")[0] == 422, "中文书请求翻译应返回 422")

        # ---------- 10. LLM 接入：界面保存配置并在运行时调用（主实例，AUTO_TRANSLATE=0） ----------
        llm = c.json("GET", "/api/settings/llm")
        check(llm["configured"] is True and llm["source"] == "env", f"未保存配置时应回退环境变量：{llm}")
        check(llm["base_url"] == stub_url and llm["model"] == "stub-translator", "环境变量配置未正确暴露")
        check(llm["has_saved"] is False and llm["env_available"] is True, "初始状态 has_saved/env_available 异常")
        check("api_key" not in llm and "stub-key" not in json.dumps(llm, ensure_ascii=False), "接口不能返回完整 API Key")
        check(bool(llm["key_hint"]) and "stub-key" not in llm["key_hint"], "密钥掩码异常")
        check(set(llm["stats"]) >= {"translated", "pending", "failed", "untranslated", "english_total"}, "LLM 状态缺少翻译统计字段")

        # 测试连接：环境变量同名接口可借用环境变量密钥
        res = c.json("POST", "/api/settings/llm/test", {"base_url": stub_url, "api_key": "", "model": "stub-translator"})
        check(res.get("ok") is True and res.get("reply") == "OK" and res.get("latency_ms", -1) >= 0, f"测试连接应成功：{res}")
        check(StubTranslateHandler.calls[-1]["auth"] == "Bearer stub-key", "同名接口测试应复用环境变量密钥")
        # 陌生地址不得借用环境变量密钥
        st, body, _ = c.raw("POST", "/api/settings/llm/test", {"base_url": "http://127.0.0.1:9/v1", "api_key": "", "model": "x"})
        check(st == 422 and "API Key" in str(body), f"陌生地址空 key 测试应返回 422：{st} {body}")
        # 鉴权失败提示
        res_bad = c.json("POST", "/api/settings/llm/test", {"base_url": stub_url, "api_key": "bad-key", "model": "stub-translator"})
        check(res_bad.get("ok") is False and "鉴权失败" in res_bad.get("error", ""), f"401 应返回鉴权失败提示：{res_bad}")
        # 参数校验
        for bad_payload, fragment in (
            ({"base_url": "ftp://x", "api_key": "k-test", "model": "m"}, "http"),
            ({"base_url": stub_url, "api_key": "k-test", "model": ""}, "模型"),
            ({"base_url": "", "api_key": "k-test", "model": "m"}, "接口地址"),
            ({"base_url": stub_url, "api_key": "bad key", "model": "m"}, "空白"),
            ({"base_url": stub_url, "api_key": "k" * 501, "model": "m"}, "过长"),
        ):
            st, body, _ = c.raw("PUT", "/api/settings/llm", bad_payload)
            check(st == 422 and fragment in str(body), f"非法配置应 422（{fragment}）：{st} {body}")

        # 保存自定义配置：带 /chat/completions 的 Base URL 要自动规整
        saved = c.json("PUT", "/api/settings/llm", {
            "base_url": stub_url + "/chat/completions", "api_key": "custom-key-123456", "model": "custom-model",
        })
        check(saved["source"] == "custom" and saved["has_saved"] is True and saved["configured"] is True, f"保存后状态异常：{saved}")
        check(saved["base_url"] == stub_url, f"Base URL 未规整：{saved['base_url']}")
        check(saved["model"] == "custom-model" and saved["key_hint"] == "cus…3456", f"保存后模型/掩码异常：{saved['model']} {saved['key_hint']}")
        check("custom-key-123456" not in json.dumps(saved, ensure_ascii=False), "保存响应泄漏了 API Key")
        check(saved.get("queued") == 0, f"AUTO_TRANSLATE=0 时不应自动排队：{saved.get('queued')}")
        # 保存的配置应真正用于翻译请求
        StubTranslateHandler.calls.clear()
        custom_book = c.json("POST", "/api/books", {
            "title": "自定义接口翻译", "type": "prompt", "shelf": "LLM 接入",
            "summary": "验证保存的配置被翻译调用。", "tags": ["LLM"], "content": prompt_content,
        }, expect=201)
        translated_custom = c.json("POST", f"/api/books/{custom_book['id']}/translate")
        check(translated_custom["zh_status"] == "done" and "桩翻译" in translated_custom["zh_content"], "自定义接口翻译未完成")
        check(bool(StubTranslateHandler.calls) and StubTranslateHandler.calls[-1]["model"] == "custom-model", "翻译请求未使用保存的模型")
        check(StubTranslateHandler.calls[-1]["auth"] == "Bearer custom-key-123456", "翻译请求未使用保存的密钥")
        # 留空 API Key = 沿用已保存的密钥；改模型
        kept = c.json("PUT", "/api/settings/llm", {"base_url": stub_url, "api_key": "", "model": "custom-model-2"})
        check(kept["model"] == "custom-model-2" and kept["key_hint"] == "cus…3456", f"留空 key 应沿用旧密钥：{kept}")
        StubTranslateHandler.calls.clear()
        c.json("POST", f"/api/books/{custom_book['id']}/translate")
        check(bool(StubTranslateHandler.calls) and StubTranslateHandler.calls[-1]["model"] == "custom-model-2", "更新模型后应使用新模型")
        check(StubTranslateHandler.calls[-1]["auth"] == "Bearer custom-key-123456", "更新模型后应沿用旧密钥")
        res_saved_key = c.json("POST", "/api/settings/llm/test", {"base_url": stub_url, "api_key": "", "model": "custom-model-2"})
        check(res_saved_key.get("ok") is True, f"应复用已保存密钥测试：{res_saved_key}")

        # 清除配置 → 回退环境变量；已有中文版不受影响
        cleared = c.json("DELETE", "/api/settings/llm")
        check(cleared["source"] == "env" and cleared["has_saved"] is False and cleared["configured"] is True, f"清除后应回退环境变量：{cleared}")
        check(cleared["key_hint"] != saved["key_hint"], "清除后密钥掩码应回到环境变量")
        check(c.json("GET", f"/api/books/{custom_book['id']}/peek")["zh_status"] == "done", "清除 LLM 配置不应删除已有中文版")
        st, body, _ = c.raw("PUT", "/api/settings/llm", {"base_url": stub_url, "api_key": "", "model": "m"})
        check(st == 422 and "API Key" in str(body), "没有已保存密钥时留空应 422")

        # ---------- 9. 自动翻译后台线程（独立实例，AUTO_TRANSLATE=1） ----------
        auto_port = free_port()
        auto_base = f"http://127.0.0.1:{auto_port}"
        auto_env = dict(env)
        auto_env.update({
            "FOLIO_PORT": str(auto_port),
            "FOLIO_DATA_DIR": str(tmp / "auto-data"),
            "FOLIO_AUTO_TRANSLATE": "1",
        })
        auto_proc = subprocess.Popen(
            [sys.executable, str(ROOT / "app.py")], cwd=str(ROOT), env=auto_env,
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
        auto_proc_ref[0] = auto_proc
        wait_ready(auto_base, auto_proc)
        ac = Client(auto_base)
        StubTranslateHandler.calls.clear()
        auto_book = ac.json("POST", "/api/books", {
            "title": "自动翻译英文提示词", "type": "prompt", "shelf": "自动翻译",
            "summary": "worker 自动翻译。", "tags": ["翻译"], "content": prompt_content,
        }, expect=201)
        check(auto_book["zh_status"] in ("pending", "translating", "done"), f"自动线程应接手翻译：{auto_book['zh_status']}")
        deadline = time.time() + 10
        detail = auto_book
        while time.time() < deadline:
            detail = ac.json("GET", f"/api/books/{auto_book['id']}/peek")
            if detail["zh_status"] in ("done", "failed"):
                break
            time.sleep(0.08)
        check(detail["zh_status"] == "done", f"后台线程自动翻译未完成：{detail.get('zh_status')} {detail.get('zh_error')}")
        check("这是桩翻译的中文结果" in detail["zh_content"] and "<do_the_thing>" in detail["zh_content"], "后台翻译结果异常")
        prev_zh = detail["zh_content"]
        edited = ac.json("PUT", f"/api/books/{auto_book['id']}", {
            "title": "自动翻译英文提示词（改）", "type": "prompt", "shelf": "自动翻译",
            "summary": "改元数据。", "tags": ["翻译"], "content": prompt_content,
        })
        check(edited["zh_status"] == "done" and edited["zh_content"] == prev_zh, "自动线程实例：改元数据不应重译")
        new_content = prompt_content.replace(
            "Never guess about code you have not opened.", "Never guess about code you have not opened. Be empirical."
        )
        edited2 = ac.json("PUT", f"/api/books/{auto_book['id']}", {
            "title": "自动翻译英文提示词（改）", "type": "prompt", "shelf": "自动翻译",
            "summary": "改正文。", "tags": ["翻译"], "content": new_content,
        })
        check(edited2["zh_status"] in ("pending", "translating", "done"), "改正文后应自动排队重译")
        deadline = time.time() + 10
        detail2 = edited2
        while time.time() < deadline:
            detail2 = ac.json("GET", f"/api/books/{auto_book['id']}/peek")
            if detail2["zh_status"] in ("done", "failed"):
                break
            time.sleep(0.08)
        check(detail2["zh_status"] == "done", "改正文后的自动重译未完成")
        check(len(StubTranslateHandler.calls) >= 2, "改正文应触发第二次翻译调用")

        # 保存一个会 401 的配置 → 改正文触发失败 → 换好配置后保存即自动补齐
        bad_saved = ac.json("PUT", "/api/settings/llm", {
            "base_url": stub_url, "api_key": "bad-key", "model": "bad-model",
        })
        check(bad_saved["source"] == "custom" and bad_saved["has_saved"] is True and bad_saved["key_hint"] == "••••", f"短密钥掩码应为全星号：{bad_saved}")
        check(bad_saved.get("queued") == 0, "没有缺失中文版时保存配置不应重新排队")
        content_bad = detail2["content"].replace("Be empirical.", "Be empirical and fail once.")
        ac.json("PUT", f"/api/books/{auto_book['id']}", {
            "title": "自动翻译英文提示词（改）", "type": "prompt", "shelf": "自动翻译",
            "summary": "触发失败。", "tags": ["翻译"], "content": content_bad,
        })
        deadline = time.time() + 10
        failed_detail = None
        while time.time() < deadline:
            failed_detail = ac.json("GET", f"/api/books/{auto_book['id']}/peek")
            if failed_detail["zh_status"] == "failed":
                break
            time.sleep(0.08)
        check(failed_detail["zh_status"] == "failed", f"401 应让翻译失败：{failed_detail['zh_status']}")
        check("鉴权失败" in failed_detail["zh_error"] and "LLM 接入" in failed_detail["zh_error"], f"失败原因应指向 LLM 接入：{failed_detail['zh_error']}")
        StubTranslateHandler.calls.clear()
        recovered = ac.json("PUT", "/api/settings/llm", {
            "base_url": stub_url, "api_key": "recover-key-9999", "model": "recover-model",
        })
        check(recovered.get("queued") == 1, f"换用可用配置保存后应把失败的 1 本重新排队：{recovered.get('queued')}")
        deadline = time.time() + 10
        recovered_detail = None
        while time.time() < deadline:
            recovered_detail = ac.json("GET", f"/api/books/{auto_book['id']}/peek")
            if recovered_detail["zh_status"] == "done":
                break
            time.sleep(0.08)
        check(recovered_detail["zh_status"] == "done" and "桩翻译" in recovered_detail["zh_content"], f"重新保存配置后未补齐中文版：{recovered_detail.get('zh_error')}")
        check(StubTranslateHandler.calls and StubTranslateHandler.calls[-1]["model"] == "recover-model" and StubTranslateHandler.calls[-1]["auth"] == "Bearer recover-key-9999", "补齐请求未使用新保存的配置")

        # ---------- 11. 启动时未接 API，界面保存后自动开始工作（独立实例，无环境变量密钥） ----------
        nokey_port = free_port()
        nokey_base = f"http://127.0.0.1:{nokey_port}"
        nokey_env = dict(env)
        nokey_env.pop("FOLIO_TRANSLATE_API_KEY", None)
        nokey_env.update({
            "FOLIO_PORT": str(nokey_port),
            "FOLIO_DATA_DIR": str(tmp / "nokey-data"),
            "FOLIO_AUTO_TRANSLATE": "1",
        })
        nokey_proc = subprocess.Popen(
            [sys.executable, str(ROOT / "app.py")], cwd=str(ROOT), env=nokey_env,
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
        extra_procs.append(nokey_proc)
        wait_ready(nokey_base, nokey_proc)
        nc = Client(nokey_base)
        before = nc.json("GET", "/api/settings/llm")
        check(before["configured"] is False and before["source"] == "none" and before["key_hint"] == "", f"无密钥实例初始状态异常：{before}")
        check(before["auto_translate"] is True and before["worker_running"] is False, "无密钥实例不应启动翻译线程")
        nokey_book = nc.json("POST", "/api/books", {
            "title": "待接入的英文提示词", "type": "prompt", "shelf": "待翻译",
            "summary": "接入后自动补齐。", "tags": ["LLM"], "content": prompt_content,
        }, expect=201)
        check(nokey_book["zh_status"] == "none", f"未接入 API 时应为 none：{nokey_book['zh_status']}")
        st0, body0, _ = nc.raw("POST", f"/api/books/{nokey_book['id']}/translate")
        check(st0 == 502 and "LLM 接入" in str(body0) and "未配置" in str(body0), f"未接入时手动翻译应提示去 LLM 接入：{st0} {body0}")
        failed_peek = nc.json("GET", f"/api/books/{nokey_book['id']}/peek")
        check(failed_peek["zh_status"] == "failed" and "LLM 接入" in failed_peek["zh_error"], "未接入时的失败原因应保留")
        StubTranslateHandler.calls.clear()
        woke = nc.json("PUT", "/api/settings/llm", {
            "base_url": stub_url, "api_key": "wake-key-2468", "model": "wake-model",
        })
        check(woke["configured"] is True and woke["source"] == "custom" and woke["worker_running"] is True, f"保存配置后应启动后台线程：{woke}")
        check(woke.get("queued") == 1, f"保存配置后应把失败的英文书排队：{woke.get('queued')}")
        deadline = time.time() + 10
        woke_detail = None
        while time.time() < deadline:
            woke_detail = nc.json("GET", f"/api/books/{nokey_book['id']}/peek")
            if woke_detail["zh_status"] == "done":
                break
            time.sleep(0.08)
        check(woke_detail["zh_status"] == "done" and "桩翻译" in woke_detail["zh_content"], f"界面接入后未自动补齐中文版：{woke_detail.get('zh_error')}")
        check(StubTranslateHandler.calls and StubTranslateHandler.calls[-1]["model"] == "wake-model" and StubTranslateHandler.calls[-1]["auth"] == "Bearer wake-key-2468", "界面接入后未调用保存的接口")

        print(f"ALL API TESTS PASSED ({CHECKS} checks)")
    finally:
        for p in [proc, auto_proc_ref[0], *extra_procs]:
            if p is not None and p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()
        shutil.rmtree(tmp, ignore_errors=True)
        stub_server.shutdown()
        stub_server.server_close()


if __name__ == "__main__":
    try:
        run()
    except AssertionError as exc:
        print("TEST FAILED:", exc)
        sys.exit(1)
    except Exception as exc:
        print("TEST ERROR:", type(exc).__name__, exc)
        sys.exit(1)
