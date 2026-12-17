# -*- coding: utf-8 -*-
"""
钉钉审批附件批量下载工具（通用版）

支持任意审批流程：运行时问你「哪个月份」「下载哪个审批单」，
流程名支持模糊查找、可以一次选多个；文件夹用表单里的某个字段值 + 审批编号命名。

用法：
    双击「每月收集附件.bat」，或者直接运行 python dingtalk_approval_files.py

    不想要问答也可以用命令行：
       python dingtalk_approval_files.py --month 2026-10 --process-name 二次分配材料审批
       python dingtalk_approval_files.py --month 2026-08~2026-10 --process-name 二次分配材料审批
       python dingtalk_approval_files.py --month 2026-10 --dry-run --limit 1

依赖：requests
"""

import argparse
import configparser
import csv
import json
import os
import re
import sys
import time
import zipfile
from datetime import datetime
from pathlib import Path

import requests

API_BASE = "https://api.dingtalk.com"
OAPI_BASE = "https://oapi.dingtalk.com"
TIMEOUT = 30
PAGE_SIZE = 20

SCRIPT_DIR = Path(__file__).resolve().parent
CONFIG_FILE = SCRIPT_DIR / "config.ini"
TOKEN_CACHE = SCRIPT_DIR / "dd_token_cache.json"
CACHE_FILE = SCRIPT_DIR / "dd_cache.json"

DEPT_FIELD = "申请部门"
NAME_EXCLUDE = ("部门", "单位", "姓名", "人员", "供应商", "客户", "公司",
                "账号", "编号", "日期", "金额", "类型", "数量", "时间")
NAME_KEYWORDS = (
    ("文件资料名称", 100), ("资料名称", 90), ("材料名称", 90), ("文件名称", 85),
    ("附件名称", 80), ("表单名称", 70), ("标题", 60), ("主题", 55),
    ("事项", 50), ("项目", 45), ("名称", 40),
)

CALLS = {}


def log(msg):
    print(msg, flush=True)


def count(api):
    CALLS[api] = CALLS.get(api, 0) + 1


# ---------------------------------------------------------------- 配置 / 缓存

def load_config():
    """读取同目录的 config.ini。"""
    cfg = configparser.ConfigParser()
    cfg.read(CONFIG_FILE, encoding="utf-8")
    ding = cfg["dingtalk"] if cfg.has_section("dingtalk") else {}
    down = cfg["download"] if cfg.has_section("download") else {}

    def pick(section, key):
        return (section.get(key) or "").strip()

    return {
        "appKey": pick(ding, "app_key"),
        "appSecret": pick(ding, "app_secret"),
        "userId": pick(ding, "user_id"),
        "processName": pick(ding, "process_name"),
        "nameField": pick(ding, "name_field"),
        "dateBy": pick(down, "date_by"),
        "lookbackMonths": pick(down, "approve_lookback_months"),
        "out": pick(down, "save_dir"),
    }


def load_cache():
    if CACHE_FILE.exists():
        try:
            return json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"templates": {}, "process_codes": {}, "name_fields": {}}


def save_cache(cache):
    CACHE_FILE.write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------------------------------------------------------------- 钉钉接口

def get_access_token(app_key, app_secret):
    """获取企业内部应用 accessToken，本机缓存，避免重复申请。"""
    if TOKEN_CACHE.exists():
        try:
            cached = json.loads(TOKEN_CACHE.read_text(encoding="utf-8"))
            if cached.get("appKey") == app_key and cached.get("expireAt", 0) > time.time() + 60:
                return cached["accessToken"]
        except Exception:
            pass

    count("令牌")
    resp = requests.post(
        API_BASE + "/v1.0/oauth2/accessToken",
        json={"appKey": app_key, "appSecret": app_secret},
        timeout=TIMEOUT,
    )
    data = resp.json() if resp.content else {}
    if resp.status_code != 200 or "accessToken" not in data:
        raise RuntimeError("获取访问令牌失败：HTTP %s %s" % (resp.status_code, data))

    TOKEN_CACHE.write_text(json.dumps({
        "appKey": app_key,
        "accessToken": data["accessToken"],
        "expireAt": time.time() + int(data.get("expireIn", 7200)) - 300,
    }, ensure_ascii=False), encoding="utf-8")
    return data["accessToken"]


def resolve_user_id(cfg, cache):
    """拿当前用户的 userId：优先用配置或缓存，其次用手机号查一次。"""
    user_id = cfg.get("userId") or cache.get("user_id") or ""
    if user_id:
        return user_id
    mobile = cfg.get("mobile") or ""
    if not mobile:
        return ""

    count("账号查询")
    resp = requests.get(
        OAPI_BASE + "/gettoken",
        params={"appkey": cfg["appKey"], "appsecret": cfg["appSecret"]},
        timeout=TIMEOUT,
    )
    oapi_token = (resp.json() or {}).get("access_token")
    if not oapi_token:
        return ""

    resp = requests.post(
        OAPI_BASE + "/topapi/v2/user/getbymobile",
        params={"access_token": oapi_token},
        json={"mobile": mobile},
        timeout=TIMEOUT,
    )
    user_id = ((resp.json() or {}).get("result") or {}).get("userid") or ""
    if user_id:
        cache["user_id"] = user_id
        save_cache(cache)
    return user_id


def list_templates(token, user_id, cache, max_age=86400):
    """当前可见的审批流程列表，本地缓存一天。"""
    cached = cache.get("templates") or {}
    if cached.get("ts", 0) > time.time() - max_age and cached.get("list"):
        return cached["list"]
    if not user_id:
        return []

    rows, page = [], 0
    while True:
        count("流程列表")
        resp = requests.get(
            API_BASE + "/v1.0/workflow/processes/userVisibilities/templates",
            headers={"x-acs-dingtalk-access-token": token},
            params={"userId": user_id, "maxResults": 100, "nextToken": page},
            timeout=TIMEOUT,
        )
        if resp.status_code != 200:
            break
        data = (resp.json() or {}).get("result") or {}
        items = data.get("processList") or []
        rows += [{"name": i.get("name"), "processCode": i.get("processCode")} for i in items]
        page = data.get("nextToken") or 0
        if not page or not items:
            break

    cache["templates"] = {"ts": time.time(), "list": rows}
    save_cache(cache)
    return rows


def exact_process_code(token, cache, name):
    """按完整名称查流程编号（能查到不在可见列表里的流程）。"""
    known = (cache.get("process_codes") or {}).get(name)
    if known:
        return known

    count("流程编号")
    resp = requests.get(
        API_BASE + "/v1.0/workflow/processCentres/schemaNames/processCodes",
        headers={"x-acs-dingtalk-access-token": token},
        params={"name": name},
        timeout=TIMEOUT,
    )
    data = resp.json() if resp.content else {}
    code = ((data.get("result") or {}) or {}).get("processCode")
    if resp.status_code != 200 or not code:
        return None

    cache.setdefault("process_codes", {})[name] = code
    save_cache(cache)
    return code


def search_processes(token, user_id, cache, keyword):
    """先在本企业流程列表里模糊找，找不到再按完整名称查。"""
    keyword = (keyword or "").strip()
    hits = []
    for item in list_templates(token, user_id, cache):
        name = item.get("name") or ""
        if keyword.lower() in name.lower():
            hits.append({"name": name, "code": item.get("processCode")})

    if hits:
        return hits

    code = exact_process_code(token, cache, keyword)
    if code:
        return [{"name": keyword, "code": code}]
    return []


def iter_instance_ids(token, process_code, start_ms, end_ms, limit=0):
    """按时间范围分页拉取审批单编号。"""
    headers = {"x-acs-dingtalk-access-token": token}
    page, got = 0, 0
    while True:
        count("审批单列表")
        resp = requests.post(
            API_BASE + "/v1.0/workflow/processes/instanceIds/query",
            headers=headers,
            json={
                "processCode": process_code,
                "startTime": start_ms,
                "endTime": end_ms,
                "maxResults": PAGE_SIZE,
                "nextToken": page,
            },
            timeout=TIMEOUT,
        )
        if resp.status_code != 200:
            raise RuntimeError("查询审批单列表失败：HTTP %s %s" % (resp.status_code, resp.text[:300]))
        body = (resp.json() or {}).get("result") or {}
        rows = body.get("list") or []
        for one in rows:
            yield one
            got += 1
            if limit and got >= limit:
                return
        page = body.get("nextToken") or 0
        if not page or not rows:
            return


def get_instance_detail(token, instance_id):
    """获取一张审批单的完整内容。"""
    count("审批单详情")
    resp = requests.get(
        API_BASE + "/v1.0/workflow/processInstances",
        headers={"x-acs-dingtalk-access-token": token},
        params={"processInstanceId": instance_id},
        timeout=TIMEOUT,
    )
    if resp.status_code != 200:
        raise RuntimeError("获取审批单详情失败：HTTP %s %s" % (resp.status_code, resp.text[:300]))
    return (resp.json() or {}).get("result") or {}


def get_download_uri(token, instance_id, file_id):
    """把附件编号换成可下载的临时直链。"""
    count("附件地址")
    resp = requests.post(
        API_BASE + "/v1.0/workflow/processInstances/spaces/files/urls/download",
        headers={"x-acs-dingtalk-access-token": token},
        json={
            "processInstanceId": instance_id,
            "fileId": file_id,
            "withCommentAttatchment": True,
        },
        timeout=TIMEOUT,
    )
    data = resp.json() if resp.content else {}
    if resp.status_code != 200:
        raise RuntimeError("获取附件下载地址失败：HTTP %s %s" % (resp.status_code, data))
    uri = ((data.get("result") or {}) or {}).get("downloadUri")
    if not uri:
        raise RuntimeError("接口没返回下载地址：%s" % data)
    return uri


# ---------------------------------------------------------------- 表单解析

def parse_value(value):
    """表单字段的值大多是一段 JSON 字符串，这里统一解成 Python 对象。"""
    if not isinstance(value, str):
        return value
    text = value.strip()
    if not text.startswith(("[", "{")):
        return text
    try:
        return json.loads(text)
    except Exception:
        return text


def value_to_text(value):
    """把字段值转成可读文本。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        parts = []
        for item in value:
            if isinstance(item, dict) and item.get("fileName"):
                size = item.get("fileSize")
                parts.append("%s%s" % (item["fileName"], "（%.0f KB）" % (size / 1024) if size else ""))
            else:
                parts.append(value_to_text(item))
        return "；".join(p for p in parts if p)
    if isinstance(value, dict):
        if value.get("rowValue"):
            pairs = []
            for cell in value["rowValue"]:
                pairs.append("%s：%s" % (cell.get("label", ""), value_to_text(cell.get("value", ""))))
            return "；".join(pairs)
        for key in ("text", "name", "value", "label"):
            if isinstance(value.get(key), str):
                return value[key]
        return ""
    return str(value)


def pick_field(detail, field_name):
    """按字段名取纯文本值。"""
    for comp in detail.get("formComponentValues") or []:
        if (comp.get("name") or "") != field_name:
            continue
        return value_to_text(parse_value(comp.get("value")))
    return ""


def table_column(detail, table_label, column_label):
    """从表格字段里取某一列的全部文本。"""
    for comp in detail.get("formComponentValues") or []:
        if (comp.get("name") or "") != table_label:
            continue
        parsed = parse_value(comp.get("value"))
        if not isinstance(parsed, list):
            continue
        values = []
        for row in parsed:
            for cell in (row or {}).get("rowValue") or []:
                if cell.get("label") == column_label:
                    text = value_to_text(cell.get("value"))
                    if text:
                        values.append(text)
        return values
    return []


def name_candidates(detail):
    """找出所有能当文件夹名的字段，按可能性排序，返回 [(字段路径, 样例值)]。"""
    raws = []
    for comp in detail.get("formComponentValues") or []:
        label = comp.get("name") or ""
        parsed = parse_value(comp.get("value"))
        if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict) and parsed[0].get("rowValue"):
            for cell in parsed[0]["rowValue"]:
                column = cell.get("label") or ""
                value = value_to_text(cell.get("value"))
                if value:
                    raws.append(("%s.%s" % (label, column), value))
        else:
            value = value_to_text(parsed)
            if value and not value.startswith("http"):
                raws.append((label, value))

    def score(path, value):
        if any(word in path for word in NAME_EXCLUDE):
            return -1
        best = 0
        for keyword, weight in NAME_KEYWORDS:
            if keyword in path:
                best = max(best, weight)
        if len(value) > 60:
            best -= 20
        if "\n" in value:
            best -= 30
        return best

    scored = [(score(path, value), path, value) for path, value in raws]
    scored = [row for row in scored if row[0] > 0]
    scored.sort(key=lambda row: (-row[0], len(row[2])))
    return [(path, value) for _, path, value in scored]


def field_value(detail, path):
    """按「字段名」或「表格名.列名」取值。"""
    if "." in path:
        table, column = path.split(".", 1)
        return table_column(detail, table, column)[:3]
    return [pick_field(detail, path)]


def _walk_for_files(node, out, source):
    """递归查找 JSON 中带 fileId 的节点。"""
    if isinstance(node, dict):
        if node.get("fileId"):
            out.append({
                "fileName": node.get("fileName") or node.get("name") or str(node.get("fileId")),
                "fileId": node["fileId"],
                "source": source,
            })
        for value in node.values():
            _walk_for_files(value, out, source)
    elif isinstance(node, list):
        for value in node:
            _walk_for_files(value, out, source)


def extract_form_attachments(detail):
    """表单里的附件，按附件编号去重。"""
    files = []
    for comp in detail.get("formComponentValues") or []:
        label = comp.get("name") or comp.get("componentType") or "表单"
        _walk_for_files(parse_value(comp.get("value")), files, label)
    return _dedup(files)


def extract_comment_attachments(detail):
    """审批记录/评论里带的附件：图片是现成链接，文件走附件编号。"""
    files = []
    for record in detail.get("operationRecords") or []:
        when = (record.get("date") or "").replace("T", " ").replace("Z", "")
        who = re.sub(r"[\[\]()\d]", "", record.get("remark") or "").strip()
        source = "评论（%s%s）" % (who or "评论", " " + when if when else "")

        for url in record.get("images") or []:
            if not isinstance(url, str) or not url:
                continue
            files.append({
                "fileName": url.split("?")[0].rstrip("/").split("/")[-1] or "评论图片.jpg",
                "url": url,
                "source": source,
            })

        for att in record.get("attachments") or []:
            if att.get("fileId"):
                files.append({
                    "fileName": att.get("fileName") or str(att.get("fileId")),
                    "fileId": att["fileId"],
                    "source": source,
                })
    return _dedup(files)


def _dedup(files):
    seen, uniq = set(), []
    for item in files:
        key = item.get("fileId") or item.get("url")
        if key in seen:
            continue
        seen.add(key)
        uniq.append(item)
    return uniq


# ---------------------------------------------------------------- 本地保存

def safe_name(name, fallback="未命名"):
    """清掉 Windows 文件名里的非法字符。"""
    name = (name or "").strip() or fallback
    name = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", name).strip()
    return name[:80].rstrip(". ")


def folder_name_for(name_text, number):
    """文件夹名 = 命名值 + 审批编号；名字太长时优先保住编号。"""
    number = safe_name(number or "", fallback="")
    suffix = "_" + number if number else ""
    budget = max(20, 100 - len(suffix))
    base = safe_name(name_text)[:budget].rstrip("_ .")
    return (base + suffix) if base else (number or "未命名审批")


KIND_BY_HEAD = (
    ("pdf", (b"%PDF-",)),
    ("jpg", (b"\xff\xd8\xff",)),
    ("png", (b"\x89PNG\r\n\x1a\n",)),
    ("gif", (b"GIF87a", b"GIF89a")),
    ("bmp", (b"BM",)),
    ("zip", (b"PK\x03\x04", b"PK\x05\x06")),
    ("ole", (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",)),
    ("rar", (b"Rar!\x1a\x07",)),
    ("7z", (b"7z\xbc\xaf\x27\x1c",)),
)
KIND_TO_EXT = {
    "pdf": ".pdf", "jpg": ".jpg", "png": ".png", "gif": ".gif", "bmp": ".bmp",
    "webp": ".webp", "zip": ".zip", "rar": ".rar", "7z": ".7z",
}
# 扩展名正常对应的真实格式
EXT_KINDS = {
    ".pdf": {"pdf"},
    ".jpg": {"jpg"}, ".jpeg": {"jpg"}, ".jpe": {"jpg"}, ".jfif": {"jpg"},
    ".png": {"png"}, ".gif": {"gif"}, ".bmp": {"bmp"}, ".webp": {"webp"},
    ".zip": {"zip"}, ".docx": {"zip"}, ".xlsx": {"zip"}, ".pptx": {"zip"}, ".ofd": {"zip"},
    ".doc": {"ole"}, ".xls": {"ole"}, ".ppt": {"ole"},
    ".wps": {"ole", "zip"}, ".et": {"ole", "zip"}, ".dps": {"ole", "zip"},
    ".rar": {"rar"}, ".7z": {"7z"},
}
ZIP_EXTS = (".zip", ".docx", ".xlsx", ".pptx", ".ofd")
ZIP_REQUIRED = {
    ".docx": "word/document.xml",
    ".xlsx": "xl/workbook.xml",
    ".pptx": "ppt/presentation.xml",
}
TEXT_EXTS = (".txt", ".csv", ".json", ".xml", ".md", ".log")


def sniff_kind(path):
    """按文件头判断真实格式，返回 pdf/jpg/png/zip/ole/... 或空字符串。"""
    with open(path, "rb") as fh:
        head = fh.read(64)
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "webp"
    for kind, signatures in KIND_BY_HEAD:
        if any(head.startswith(sig) for sig in signatures):
            return kind
    return ""


def verify_file(path, ext=None):
    """校验文件是否完整、真实格式是否和扩展名一致。

    返回 (是否可用, 原因, 建议扩展名)：
      - 可用且扩展名没问题：(True, "", None)
      - 可用但扩展名和真实格式不符：(True, "", ".jpg")  例如钉钉把 JPEG 命名成 .png
      - 空文件/残缺/网页报错等：(False, "原因", None)
    """
    path = Path(path)
    ext = (ext if ext is not None else path.suffix).lower()
    try:
        size = path.stat().st_size
    except OSError:
        return False, "文件不存在", None
    if size == 0:
        return False, "文件为空", None

    with open(path, "rb") as fh:
        head = fh.read(4096)
        fh.seek(max(0, size - 4096))
        tail = fh.read()

    # 任何格式都不该长成网页；.html/.htm 除外
    sniff = head.lstrip()[:64].lower()
    if ext not in (".html", ".htm") and (sniff.startswith(b"<!doctype html") or sniff.startswith(b"<html")
                                         or sniff.startswith(b"<head") or sniff.startswith(b"<body")):
        return False, "内容其实是网页/错误页，不是真正的附件", None
    # 小文件里如果是接口报错 JSON，基本也是没下到真文件
    if ext not in TEXT_EXTS and size < 2048 and sniff.startswith(b'{"code'):
        return False, "内容是接口报错信息，不是真正的附件", None

    kind = sniff_kind(path)
    expected = EXT_KINDS.get(ext)
    fix_ext = None

    if kind:
        if expected and kind not in expected:
            fix_ext = KIND_TO_EXT.get(kind)
            if not fix_ext:
                return False, "文件头是 %s，和扩展名 %s 对不上" % (kind, ext or "无"), None
        elif not expected and ext not in (".txt", ".csv", ".json", ".xml", ".md", ".log", ".html", ".htm"):
            # 扩展名不认识（如 .jp）但内容是标准格式：纠正扩展名
            fix_ext = KIND_TO_EXT.get(kind)
    elif expected:
        return False, "文件头不对，不是有效的 %s 文件" % (ext or "附件"), None

    # 按真实内容做完整性校验
    if kind == "pdf" and b"%%EOF" not in tail:
        return False, "PDF 结尾不完整（可能下载中断）", None
    if kind == "png" and b"IEND" not in tail:
        return False, "PNG 结尾不完整（可能下载中断）", None
    if kind == "zip":
        try:
            with zipfile.ZipFile(path) as zf:
                infos = zf.infolist()
                if not infos:
                    return False, "压缩包是空的", None
                names = {info.filename for info in infos}
                need = ZIP_REQUIRED.get(ext)
                if need and need not in names:
                    return False, "压缩包里缺少 %s，文件可能已损坏" % need, None
                if size <= 30 * 1024 * 1024:
                    bad = zf.testzip()
                    if bad:
                        return False, "压缩包内文件 %s 损坏" % bad, None
        except zipfile.BadZipFile as exc:
            return False, "压缩包损坏：%s" % exc, None

    if fix_ext and fix_ext.lower() == ext.lower():
        fix_ext = None
    return True, "", fix_ext


def download_file(url, dest, retries=3):
    """带重试和校验的下载：先下到 .part，校验通过才放到最终位置。

    返回 (是否成功, 字节数, 错误信息, 最终路径, 备注)。
    扩展名和真实格式不符时（例如 .png 实际是 JPEG），会自动按真实格式保存。
    """
    dest = Path(dest)
    part = dest.with_name(dest.name + ".part")
    last_err = "下载失败"
    for attempt in range(1, retries + 1):
        try:
            with requests.get(url, stream=True, timeout=120) as resp:
                if resp.status_code != 200:
                    last_err = "HTTP %s" % resp.status_code
                else:
                    expected = (resp.headers.get("Content-Length") or "").strip()
                    if expected.isdigit() and not resp.headers.get("Content-Encoding"):
                        expected = int(expected)
                    else:
                        expected = None

                    dest.parent.mkdir(parents=True, exist_ok=True)
                    size = 0
                    with open(part, "wb") as fh:
                        for chunk in resp.iter_content(chunk_size=65536):
                            if chunk:
                                fh.write(chunk)
                                size += len(chunk)

                    if size == 0:
                        last_err = "下载内容为空"
                    elif expected is not None and size != expected:
                        last_err = "文件不完整（应为 %d 字节，实际 %d 字节）" % (expected, size)
                    else:
                        ok, reason, fix_ext = verify_file(part, dest.suffix)
                        if ok:
                            final, note = dest, ""
                            if fix_ext:
                                final = dest.with_suffix(fix_ext)
                                if final.exists() and final.stat().st_size != size:
                                    final = dest.with_name(dest.name + fix_ext)
                                note = "扩展名%s与实际格式不符，已保存为 %s" % (
                                    dest.suffix or "为空", final.name)
                            os.replace(str(part), str(final))
                            return True, size, "", final, note
                        last_err = "文件校验不通过：%s" % reason
        except Exception as exc:
            last_err = str(exc)
        try:
            if part.exists():
                part.unlink()
        except OSError:
            pass
        time.sleep(1.5 * attempt)
    return False, 0, last_err, None, ""


def write_number_file(folder, detail, month, instance_id=""):
    """在文件夹里写一份审批编号，方便以后检索。"""
    lines = [
        "审批编号：%s" % (detail.get("businessId") or ""),
        "审批标题：%s" % (detail.get("title") or ""),
        "申请部门：%s" % (detail.get("originatorDeptName") or ""),
        "提交时间：%s" % show_time(detail.get("createTime")),
        "通过时间：%s" % (show_time(detail.get("finishTime")) if detail.get("finishTime") else "（未通过或尚未结束）"),
        "当前状态：%s" % (detail.get("status") or ""),
        "实例ID：%s" % instance_id,
        "所属月份：%s" % month,
    ]
    (folder / "审批编号.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- 月份

def norm_month(text):
    """把 2026-8 / 2026/08 / 2026年8月 统一成 2026-08。"""
    match = re.match(r"^\s*(\d{4})\s*[-/.年\s]?\s*(\d{1,2})\s*月?\s*$", text)
    if not match:
        return None
    year, month = int(match.group(1)), int(match.group(2))
    if not (2000 <= year <= 2100 and 1 <= month <= 12):
        return None
    return "%04d-%02d" % (year, month)


def parse_months(text):
    """'2026-10' 或 '2026-08~2026-10' -> ['2026-08', ..., '2026-10']。"""
    text = (text or "").strip().replace("～", "~").replace("至", "~")
    if not text:
        return []
    if "~" in text:
        left, right = text.split("~", 1)
    else:
        left = right = text
    start, end = norm_month(left), norm_month(right)
    if not start or not end:
        return []
    if start > end:
        start, end = end, start

    months = []
    year, month = int(start[:4]), int(start[5:7])
    end_year, end_month = int(end[:4]), int(end[5:7])
    while (year, month) <= (end_year, end_month):
        months.append("%04d-%02d" % (year, month))
        month += 1
        if month > 12:
            year, month = year + 1, 1
    return months


def month_bounds(month_str):
    """'2026-10' -> (当月起始毫秒, 当月结束毫秒)。"""
    start = int(time.mktime(time.strptime(month_str + "-01", "%Y-%m-%d")) * 1000)
    year, mon = int(month_str[:4]), int(month_str[5:7])
    if mon == 12:
        year, mon = year + 1, 1
    else:
        mon += 1
    end = int(time.mktime(time.strptime("%04d-%02d-01" % (year, mon), "%Y-%m-%d")) * 1000) - 1
    return start, min(end, int(time.time() * 1000))


def shift_month(month_str, delta):
    """月份加减：shift_month('2026-01', -2) -> '2025-11'。"""
    year, mon = int(month_str[:4]), int(month_str[5:7])
    index = year * 12 + (mon - 1) + delta
    return "%04d-%02d" % (index // 12, index % 12 + 1)


def parse_time_ms(value):
    """把钉钉返回的时间（毫秒数 / ISO 字符串 / 普通日期字符串）统一成毫秒。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = int(value)
        return number if number > 10 ** 11 else number * 1000
    text = str(value).strip()
    if not text:
        return None
    if re.fullmatch(r"\d{10,13}", text):
        number = int(text)
        return number if number > 10 ** 11 else number * 1000
    iso = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        dt = datetime.fromisoformat(iso)
        return int(dt.timestamp() * 1000)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y/%m/%d %H:%M:%S"):
        try:
            return int(time.mktime(time.strptime(text[:19], fmt)) * 1000)
        except ValueError:
            pass
    return None


def detail_submit_ms(detail):
    return parse_time_ms(detail.get("createTime"))


def detail_approve_ms(detail):
    for key in ("finishTime", "approvedTime", "approveTime"):
        ms = parse_time_ms(detail.get(key))
        if ms:
            return ms
    return None


def show_time(value):
    ms = parse_time_ms(value)
    if ms:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ms / 1000))
    return str(value or "").replace("T", " ").replace("Z", "")


def ms_to_month(ms):
    return time.strftime("%Y-%m", time.localtime(ms / 1000))


def normalize_date_by(text):
    """把「按提交时间/按通过时间」的各种写法统一成 submit / approve。"""
    text = (text or "").strip().lower()
    if text in ("", "submit", "create", "created", "提交", "提交时间", "审批提交时间", "申请时间"):
        return "submit"
    if text in ("approve", "approved", "finish", "通过", "通过时间", "审批通过", "审批通过时间", "审批通过时间"):
        return "approve"
    return ""


# ---------------------------------------------------------------- 问答

def ask_months():
    this_month = time.strftime("%Y-%m")
    log("")
    log("第 1 步：要收集哪个月份？")
    log("  格式：2026-10（单月）或 2026-08~2026-10（月份范围）")
    log("  直接回车 = 本月 %s" % this_month)
    while True:
        try:
            text = input("> ").strip()
        except EOFError:
            text = ""
        if not text:
            return [this_month]
        months = parse_months(text)
        if months:
            if len(months) > 12:
                log("  范围太大了（%d 个月），确认要一次跑完吗？回车继续，输入 n 重填。" % len(months))
                try:
                    if input("> ").strip().lower() == "n":
                        continue
                except EOFError:
                    pass
            return months
        log("  没看懂这个格式，再输一次。例子：2026-10 或 2026-08~2026-10")


def ask_date_by(default="submit"):
    names = {"submit": "审批提交时间", "approve": "审批通过时间"}
    default = default if default in names else "submit"
    log("")
    log("第 2 步：按哪个时间筛选月份？")
    log("  1) 审批提交时间（按申请提交的月份归档）")
    log("  2) 审批通过时间（按审批通过的月份归档，会往前多查几个月，稍慢）")
    log("  直接回车 = %s" % names[default])
    while True:
        try:
            text = input("> ").strip().lower()
        except EOFError:
            text = ""
        if not text:
            return default
        if text in ("1", "提交", "提交时间", "审批提交时间"):
            return "submit"
        if text in ("2", "通过", "通过时间", "审批通过时间", "审批通过"):
            return "approve"
        log("  只能输入 1 或 2，再试一次。")


def ask_processes(token, user_id, cache, default_name=""):
    log("")
    log("第 3 步：要下载哪个审批单？")
    log("  输入关键字就行，比如「二次分配」「报销」")
    if default_name:
        log("  直接回车 = 上次用的「%s」" % default_name)
    while True:
        try:
            keyword = input("> ").strip()
        except EOFError:
            log("  没有输入，已退出。")
            return []
        if not keyword and default_name:
            keyword = default_name
        if not keyword:
            log("  请输入关键字（直接回车不能留空）。")
            continue

        hits = search_processes(token, user_id, cache, keyword)
        if not hits:
            log("  没找到匹配的审批流程。换个别名试试，或者直接输入完整流程名。")
            continue

        if len(hits) == 1:
            log("  找到 1 个：%s" % hits[0]["name"])
            log("  回车确认，输入 n 重新搜。")
            try:
                if input("> ").strip().lower() == "n":
                    continue
            except EOFError:
                pass
            return [hits[0]]

        log("  找到 %d 个：" % len(hits))
        for index, item in enumerate(hits, 1):
            log("    %d) %s" % (index, item["name"]))
        log("  输入序号，多个用逗号隔开；回车 = 全部：")
        try:
            raw = input("> ").strip()
        except EOFError:
            raw = ""
        if not raw:
            return hits
        picked = []
        for part in re.split(r"[,，\s]+", raw):
            if part.isdigit() and 1 <= int(part) <= len(hits):
                picked.append(hits[int(part) - 1])
        if picked:
            return picked
        log("  序号不对，再试一次。")


def ask_name_field(token, cache, process_name, sample_detail):
    """问用户用哪个字段命名；选过的会记住。"""
    saved = (cache.get("name_fields") or {}).get(process_name)
    if saved:
        return saved

    candidates = name_candidates(sample_detail)
    if not candidates:
        return ""

    log("")
    log("第 4 步：文件夹用什么名字？下面这些字段可以选：")
    for index, (path, value) in enumerate(candidates[:8], 1):
        log("    %d) %s    例：%s" % (index, path, value[:40]))
    log("  输入序号，回车 = 1")
    try:
        raw = input("> ").strip()
    except EOFError:
        raw = ""

    chosen = candidates[0][0]
    if raw.isdigit() and 1 <= int(raw) <= min(8, len(candidates)):
        chosen = candidates[int(raw) - 1][0]

    cache.setdefault("name_fields", {})[process_name] = chosen
    save_cache(cache)
    log("  已记住：%s（以后这个流程不再问）" % chosen)
    return chosen


# ---------------------------------------------------------------- 主流程

def parse_lookback(args, cfg):
    """按通过时间筛选时，往前多查几个月。"""
    raw = args.lookback_months if args.lookback_months is not None else (cfg.get("lookbackMonths") or 6)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = 6
    return max(0, min(value, 60))


def main():
    parser = argparse.ArgumentParser(description="批量下载钉钉审批单里的附件")
    parser.add_argument("--month", help="月份或范围，如 2026-10、2026-08~2026-10；不填则问答")
    parser.add_argument("--process-name", help="审批流程名称；不填则问答")
    parser.add_argument("--name-field", help="给文件夹命名的字段，如 明细.文件资料名称")
    parser.add_argument("--date-by", default=None,
                        help="按哪个时间筛选月份：submit=审批提交时间（默认），approve=审批通过时间")
    parser.add_argument("--lookback-months", type=int, default=None,
                        help="按通过时间筛选时，提交时间往前多查几个月，默认 6")
    parser.add_argument("--status", default="COMPLETED",
                        help="只要什么状态的单子，默认 COMPLETED（审批完成）；传 ALL 表示不限")
    parser.add_argument("--limit", type=int, default=0, help="每个流程最多处理多少张单子，0 表示全部")
    parser.add_argument("--out", default=None, help="保存位置，默认取 config.ini 里的 save_dir")
    parser.add_argument("--dry-run", action="store_true", help="只看清单，不下载")
    args = parser.parse_args()

    cfg = load_config()
    out_dir = args.out or cfg.get("out") or str(SCRIPT_DIR / "审批附件")

    missing = [name for name, value in (("app_key", cfg.get("appKey")), ("app_secret", cfg.get("appSecret"))) if not value]
    if missing:
        log("config.ini 里这几项还没填：%s" % "、".join(missing))
        return

    cache = load_cache()

    log("=== 钉钉审批附件下载 ===")
    log("正在获取访问令牌 ...")
    token = get_access_token(cfg["appKey"], cfg["appSecret"])
    user_id = resolve_user_id(cfg, cache)

    interactive = not (args.month and args.process_name)
    if interactive:
        months = ask_months() if not args.month else parse_months(args.month)
        if not months:
            log("月份格式不对：%s（例子：2026-10 或 2026-08~2026-10）" % (args.month or ""))
            return
    else:
        months = parse_months(args.month)
        if not months:
            log("月份格式不对：%s（例子：2026-10 或 2026-08~2026-10）" % args.month)
            return

    # 日期口径：命令行 > config.ini > 上次选择 > 默认提交时间；问答时问一次并记住
    if args.date_by:
        date_by = normalize_date_by(args.date_by)
        if not date_by:
            log("--date-by 只能是 submit（审批提交时间）或 approve（审批通过时间）")
            return
    else:
        default_date_by = normalize_date_by(cfg.get("dateBy")) or \
            normalize_date_by(cache.get("date_by")) or "submit"
        if interactive:
            date_by = ask_date_by(default_date_by)
            if cache.get("date_by") != date_by:
                cache["date_by"] = date_by
                save_cache(cache)
        else:
            date_by = default_date_by

    if interactive:
        if args.process_name:
            targets = [{"name": args.process_name,
                        "code": exact_process_code(token, cache, args.process_name)}]
            if not targets[0]["code"]:
                log("找不到流程：%s" % args.process_name)
                return
        else:
            targets = ask_processes(token, user_id, cache, cfg.get("processName") or "")
            if not targets:
                log("没有选择流程，结束。")
                return
    else:
        targets = []
        for name in [x.strip() for x in args.process_name.split(",") if x.strip()]:
            code = exact_process_code(token, cache, name)
            if code:
                targets.append({"name": name, "code": code})
            else:
                log("跳过找不到的流程：%s" % name)
        if not targets:
            log("没有可下载的流程，结束。")
            return

    lookback = parse_lookback(args, cfg)
    date_label = "审批通过时间" if date_by == "approve" else "审批提交时间"

    log("")
    log("准备下载：")
    log("  月份：%s" % "、".join(months))
    log("  口径：按%s筛选（归档到该时间所在的月份）" % date_label)
    if date_by == "approve":
        log("  说明：接口只能按提交时间拉单，会从所选最早月份往前多查 %d 个月，再按通过时间过滤。" % lookback)
    log("  流程：%s" % "、".join(t["name"] for t in targets))
    log("  范围：%s" % ("只下载审批通过的" if (args.status or "COMPLETED").upper() != "ALL"
                        else "全部状态的单子"))

    # 命名规则：命令行 > config.ini > 每个流程单独问一次
    name_fields = {}
    for target in targets:
        name_fields[target["name"]] = args.name_field or cfg.get("nameField") or \
            (cache.get("name_fields") or {}).get(target["name"], "")

    if interactive and not args.name_field and not cfg.get("nameField"):
        for target in targets:
            if (cache.get("name_fields") or {}).get(target["name"]):
                continue
            ids = list(iter_instance_ids(token, target["code"], *month_bounds(months[-1]), limit=1))
            if not ids:
                continue
            detail = get_instance_detail(token, ids[0])
            name_fields[target["name"]] = ask_name_field(token, cache, target["name"], detail)

    out_root = Path(out_dir)
    rows = []
    ok_count = fail_count = exist_count = comment_count = skip_count = 0
    other_month_count = no_time_count = 0
    wanted = (args.status or "COMPLETED").upper()

    for target in targets:
        process_name = target["name"]
        name_field = name_fields.get(process_name) or ""

        query_start = month_bounds(shift_month(months[0], -lookback) if date_by == "approve" else months[0])[0]
        query_end = month_bounds(months[-1])[1]
        log("")
        log("【%s】按%s：%s ~ %s" % (process_name, date_label, months[0], months[-1]))
        if date_by == "approve":
            log("  拉取区间（按提交时间）：%s ~ %s" % (
                show_time(query_start), show_time(query_end)))
        try:
            instance_ids = list(iter_instance_ids(token, target["code"], query_start, query_end, 0))
        except Exception as exc:
            log("  读取列表失败：%s" % exc)
            fail_count += 1
            continue
        log("  按提交时间共查到 %d 张审批单，正在读取详情并筛选 ..." % len(instance_ids))

        buckets = {m: [] for m in months}
        proc_other = proc_no_time = 0
        for index, instance_id in enumerate(instance_ids, 1):
            try:
                detail = get_instance_detail(token, instance_id)
            except Exception as exc:
                log("  [%d/%d] 读取失败：%s" % (index, len(instance_ids), exc))
                fail_count += 1
                continue

            if date_by == "approve":
                when_ms = detail_approve_ms(detail)
                if not when_ms:
                    proc_no_time += 1
                    continue
                month = ms_to_month(when_ms)
                if month not in buckets:
                    proc_other += 1
                    continue
            else:
                when_ms = detail_submit_ms(detail)
                if not when_ms:
                    proc_no_time += 1
                    continue
                month = ms_to_month(when_ms)
                if month not in buckets:
                    proc_other += 1
                    continue

            buckets[month].append((when_ms, instance_id, detail))

        other_month_count += proc_other
        no_time_count += proc_no_time
        total_in = sum(len(v) for v in buckets.values())
        if date_by == "approve":
            log("  按通过时间筛选：落在所选月份 %d 张，其他月份通过 %d 张，无通过时间 %d 张。" % (
                total_in, proc_other, proc_no_time))
        elif proc_other or proc_no_time:
            log("  筛选结果：落在所选月份 %d 张，其他月份 %d 张，时间缺失 %d 张。" % (
                total_in, proc_other, proc_no_time))

        processed = 0
        for month in months:
            entries = sorted(buckets[month], key=lambda row: row[0])
            month_dir = out_root / safe_name(process_name) / month
            log("")
            log("【%s】%s（%d 张）" % (process_name, month, len(entries)))
            log("  保存到：%s" % month_dir)

            for index, (when_ms, instance_id, detail) in enumerate(entries, 1):
                if args.limit and processed >= args.limit:
                    break
                processed += 1

                title = detail.get("title") or "未命名审批"
                status = detail.get("status") or ""
                result = detail.get("result") or ""
                number = detail.get("businessId") or instance_id
                if wanted != "ALL" and status.upper() != wanted:
                    skip_count += 1
                    continue
                if status.upper() == "COMPLETED" and result and result.lower() != "agree":
                    skip_count += 1
                    continue

                dept = pick_field(detail, DEPT_FIELD) or detail.get("originatorDeptName") or ""
                names = field_value(detail, name_field) if name_field else []
                names = [n for n in names if n]
                folder_name = folder_name_for("_".join(names) if names else title, number)

                form_files = extract_form_attachments(detail)
                comment_files = extract_comment_attachments(detail)
                log("  [%d/%d] %s  表单附件 %d 个，评论附件 %d 个" % (
                    index, len(entries), folder_name, len(form_files), len(comment_files)))

                folder = month_dir / folder_name
                if not args.dry_run:
                    folder.mkdir(parents=True, exist_ok=True)
                    write_number_file(folder, detail, month, instance_id)

                comment_count += len(comment_files)

                for att in form_files + comment_files:
                    file_name = safe_name(att["fileName"])
                    dest = folder / file_name
                    if args.dry_run:
                        log("      - %s（来自：%s）" % (file_name, att["source"]))
                        rows.append([process_name, month, folder_name, number, title, dept, instance_id,
                                     status, file_name, "待下载", att["source"], str(dest)])
                        continue

                    if dest.exists():
                        existing_ok, reason, fix_ext = verify_file(dest)
                        if existing_ok:
                            saved = dest
                            if fix_ext:
                                target = dest.with_suffix(fix_ext)
                                if not target.exists():
                                    try:
                                        dest.rename(target)
                                        saved = target
                                        log("      · %s 已存在，但扩展名与实际格式不符，已改名为 %s" % (
                                            file_name, target.name))
                                    except OSError as exc:
                                        log("      ! %s 扩展名需改为 %s，但改名失败：%s" % (file_name, fix_ext, exc))
                                else:
                                    log("      · %s 已存在，实际是 %s（同名目标已存在，未改名）" % (
                                        file_name, fix_ext))
                            exist_count += 1
                            log("      · %s（已存在且校验通过，跳过）" % saved.name)
                            rows.append([process_name, month, folder_name, number, title, dept, instance_id,
                                         status, saved.name, "已存在", att["source"], str(saved)])
                            continue
                        log("      ! %s 已存在但校验不通过（%s），重新下载" % (file_name, reason))
                        try:
                            dest.unlink()
                        except OSError as exc:
                            log("      × 删不掉旧文件：%s" % exc)
                            fail_count += 1
                            rows.append([process_name, month, folder_name, number, title, dept, instance_id,
                                         status, file_name, "失败", "旧文件损坏且无法删除：%s" % exc, str(dest)])
                            continue

                    try:
                        uri = att["url"] if att.get("url") else get_download_uri(token, instance_id, att["fileId"])
                        ok, size, err, saved_dest, note = download_file(uri, dest)
                    except Exception as exc:
                        ok, size, err, saved_dest, note = False, 0, str(exc), None, ""

                    if ok:
                        ok_count += 1
                        tag = "  ← 评论附件" if att["source"].startswith("评论") else ""
                        extra = "；%s" % note if note else ""
                        log("      √ %s（%.1f KB，校验通过%s）%s" % (
                            saved_dest.name, size / 1024, extra, tag))
                        rows.append([process_name, month, folder_name, number, title, dept, instance_id,
                                     status, saved_dest.name, "成功", att["source"], str(saved_dest)])
                    else:
                        fail_count += 1
                        log("      × %s 失败：%s" % (file_name, err))
                        rows.append([process_name, month, folder_name, number, title, dept, instance_id,
                                     status, file_name, "失败", err, ""])

    out_root.mkdir(parents=True, exist_ok=True)
    report = out_root / ("审批附件清单_%s.csv" % time.strftime("%Y%m%d_%H%M"))
    with open(report, "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh)
        writer.writerow(["审批流程", "月份", "资料名称", "审批编号", "审批标题", "申请部门",
                         "实例ID", "状态", "附件名", "结果", "来源", "本地路径"])
        writer.writerows(rows)

    log("")
    log("完成：新下载 %d 个，已存在跳过 %d 个，失败 %d 个（其中评论附件 %d 个），"
        "另有 %d 张单子因状态不符跳过。" % (
            ok_count, exist_count, fail_count, comment_count, skip_count))
    if date_by == "approve":
        log("按通过时间筛选：其他月份通过 %d 张，无通过时间 %d 张，未纳入本次。" % (
            other_month_count, no_time_count))
    elif other_month_count or no_time_count:
        log("时间筛选：其他月份 %d 张，时间缺失 %d 张，未纳入本次。" % (
            other_month_count, no_time_count))
    log("附件保存在：%s" % out_root)
    log("清单：%s" % report)
    if CALLS:
        log("本次接口调用：%s" % "、".join("%s %d 次" % (k, v) for k, v in CALLS.items()))
    if args.dry_run:
        log("（当前是预览模式，没有真正下载文件）")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("\n已手动中断。")
        sys.exit(130)
    except Exception as exc:
        log("\n出错了：%s" % exc)
        sys.exit(1)
