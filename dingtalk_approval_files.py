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
import re
import sys
import time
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


def download_file(url, dest, retries=3):
    """带重试下载，返回 (是否成功, 字节数, 错误信息)。"""
    last_err = ""
    for attempt in range(1, retries + 1):
        try:
            with requests.get(url, stream=True, timeout=120) as resp:
                if resp.status_code != 200:
                    last_err = "HTTP %s" % resp.status_code
                else:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    size = 0
                    with open(dest, "wb") as fh:
                        for chunk in resp.iter_content(chunk_size=65536):
                            if chunk:
                                fh.write(chunk)
                                size += len(chunk)
                    if size == 0:
                        last_err = "下载内容为空"
                    else:
                        return True, size, ""
        except Exception as exc:
            last_err = str(exc)
        time.sleep(1.5 * attempt)
    return False, 0, last_err


def write_number_file(folder, detail, month, instance_id=""):
    """在文件夹里写一份审批编号，方便以后检索。"""
    lines = [
        "审批编号：%s" % (detail.get("businessId") or ""),
        "审批标题：%s" % (detail.get("title") or ""),
        "申请部门：%s" % (detail.get("originatorDeptName") or ""),
        "提交时间：%s" % (detail.get("createTime") or "").replace("T", " ").replace("Z", ""),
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


def ask_processes(token, user_id, cache, default_name=""):
    log("")
    log("第 2 步：要下载哪个审批单？")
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
    log("第 3 步：文件夹用什么名字？下面这些字段可以选：")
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

def main():
    parser = argparse.ArgumentParser(description="批量下载钉钉审批单里的附件")
    parser.add_argument("--month", help="月份或范围，如 2026-10、2026-08~2026-10；不填则问答")
    parser.add_argument("--process-name", help="审批流程名称；不填则问答")
    parser.add_argument("--name-field", help="给文件夹命名的字段，如 明细.文件资料名称")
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
        months = parse_months(args.month)
        if not months:
            log("月份格式不对：%s（例子：2026-10 或 2026-08~2026-10）" % args.month)
            return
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

    log("")
    log("准备下载：")
    log("  月份：%s" % "、".join(months))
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

    for target in targets:
        process_name = target["name"]
        name_field = name_fields.get(process_name) or ""

        for month in months:
            start_ms, end_ms = month_bounds(month)
            log("")
            log("【%s】%s" % (process_name, month))
            month_dir = out_root / safe_name(process_name) / month
            log("  保存到：%s" % month_dir)
            try:
                instance_ids = list(iter_instance_ids(token, target["code"], start_ms, end_ms, args.limit))
            except Exception as exc:
                log("  读取列表失败：%s" % exc)
                fail_count += 1
                continue
            log("  共 %d 张审批单。" % len(instance_ids))

            for index, instance_id in enumerate(instance_ids, 1):
                try:
                    detail = get_instance_detail(token, instance_id)
                except Exception as exc:
                    log("  [%d/%d] 读取失败：%s" % (index, len(instance_ids), exc))
                    fail_count += 1
                    continue

                title = detail.get("title") or "未命名审批"
                status = detail.get("status") or ""
                result = detail.get("result") or ""
                number = detail.get("businessId") or instance_id
                wanted = (args.status or "COMPLETED").upper()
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
                    index, len(instance_ids), folder_name, len(form_files), len(comment_files)))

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

                    if dest.exists() and dest.stat().st_size > 0:
                        exist_count += 1
                        log("      · %s（已存在，跳过）" % file_name)
                        rows.append([process_name, month, folder_name, number, title, dept, instance_id,
                                     status, file_name, "已存在", att["source"], str(dest)])
                        continue

                    try:
                        uri = att["url"] if att.get("url") else get_download_uri(token, instance_id, att["fileId"])
                        ok, size, err = download_file(uri, dest)
                    except Exception as exc:
                        ok, size, err = False, 0, str(exc)

                    if ok:
                        ok_count += 1
                        tag = "  ← 评论附件" if att["source"].startswith("评论") else ""
                        log("      √ %s（%.1f KB）%s" % (file_name, size / 1024, tag))
                        rows.append([process_name, month, folder_name, number, title, dept, instance_id,
                                     status, file_name, "成功", att["source"], str(dest)])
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
