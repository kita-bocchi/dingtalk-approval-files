# -*- coding: utf-8 -*-
"""
钉钉审批附件批量下载工具

用途：把指定审批流程的审批单按月收下来：
      · 每张审批单一个文件夹，文件夹名取表单里的「文件资料名称」字段
      · 表单里的附件原样下载（不少一个、不多一个）
      · 审批评论里带的图片 / 附件也一并下载，来源会标注成评论
      · 文件夹里放一份「审批编号.txt」，方便以后检索
      · 总目录里汇总一份清单 CSV，逐条记录每个附件的来源和落地路径

用法：
    1. 在 config.ini 里填好 app_key / app_secret 和 process_name
    2. 运行：
       python dingtalk_approval_files.py                    # 收集本月
       python dingtalk_approval_files.py --month 2026-09    # 收集指定月份
       python dingtalk_approval_files.py --dry-run          # 只看清单，不下载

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
TIMEOUT = 30
PAGE_SIZE = 20

SCRIPT_DIR = Path(__file__).resolve().parent
CONFIG_FILE = SCRIPT_DIR / "config.ini"
TOKEN_CACHE = SCRIPT_DIR / "dd_token_cache.json"

NAME_FIELD = "文件资料名称"   # 用来给文件夹命名的表单字段
DEPT_FIELD = "申请部门"       # 只用于清单里标注部门


def log(msg):
    print(msg, flush=True)


# ---------------------------------------------------------------- 配置读写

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
        "processName": pick(ding, "process_name"),
        "out": pick(down, "save_dir"),
    }


# ---------------------------------------------------------------- 钉钉接口

def get_access_token(app_key, app_secret):
    """获取企业内部应用 accessToken，本机缓存，避免重复申请。"""
    if TOKEN_CACHE.exists():
        try:
            cache = json.loads(TOKEN_CACHE.read_text(encoding="utf-8"))
            if cache.get("appKey") == app_key and cache.get("expireAt", 0) > time.time() + 60:
                return cache["accessToken"]
        except Exception:
            pass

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


def get_process_code(token, name):
    """按审批流程名称换流程编号。"""
    resp = requests.get(
        API_BASE + "/v1.0/workflow/processCentres/schemaNames/processCodes",
        headers={"x-acs-dingtalk-access-token": token},
        params={"name": name},
        timeout=TIMEOUT,
    )
    data = resp.json() if resp.content else {}
    code = ((data.get("result") or {}) or {}).get("processCode")
    if resp.status_code != 200 or not code:
        raise RuntimeError("找不到名为「%s」的审批流程：HTTP %s %s" % (name, resp.status_code, data))
    return code


def iter_instance_ids(token, process_code, start_ms, end_ms, limit=0):
    """按时间范围分页拉取审批单编号。"""
    headers = {"x-acs-dingtalk-access-token": token}
    page, got = 0, 0
    while True:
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
    """从表格字段里取某一列的文本，比如「明细」表里的「文件资料名称」。"""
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


def _walk_for_files(node, out, source):
    """递归查找 JSON 中带 fileId 的节点（附件控件、图片控件的值都长这样）。"""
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
    """文件夹名 = 资料名称 + 审批编号；名字太长时优先保住编号。"""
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


# ---------------------------------------------------------------- 辅助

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


# ---------------------------------------------------------------- 主流程

def main():
    parser = argparse.ArgumentParser(description="批量下载钉钉审批单里的附件")
    parser.add_argument("--month", help="要收集的月份，格式 2026-10，默认本月")
    parser.add_argument("--process-name", help="审批流程名称，默认取 config.ini 里的 process_name")
    parser.add_argument("--name-field", default=NAME_FIELD, help="给文件夹命名的表单字段，默认「文件资料名称」")
    parser.add_argument("--status", help="只要某个状态的单子，比如 COMPLETED（默认全部）")
    parser.add_argument("--limit", type=int, default=0, help="最多处理多少张单子，0 表示全部")
    parser.add_argument("--out", default=None, help="保存位置，默认取 config.ini 里的 save_dir")
    parser.add_argument("--dry-run", action="store_true", help="只看清单，不下载")
    args = parser.parse_args()

    cfg = load_config()
    process_name = args.process_name or cfg.get("processName")
    out_dir = args.out or cfg.get("out") or str(SCRIPT_DIR / "审批附件")

    missing = [name for name, value in (("app_key", cfg.get("appKey")), ("app_secret", cfg.get("appSecret"))) if not value]
    if missing:
        log("config.ini 里这几项还没填：%s" % "、".join(missing))
        return
    if not process_name:
        log("config.ini 里没填 process_name（要收集的审批流程名称）。")
        return

    month = args.month or time.strftime("%Y-%m")
    start_ms, end_ms = month_bounds(month)

    log("正在获取访问令牌 ...")
    token = get_access_token(cfg["appKey"], cfg["appSecret"])

    log("正在找流程：%s" % process_name)
    process_code = get_process_code(token, process_name)

    log("正在读取 %s 的审批单列表 ..." % month)
    instance_ids = list(iter_instance_ids(token, process_code, start_ms, end_ms, args.limit))
    log("共 %d 张审批单。" % len(instance_ids))
    if not instance_ids:
        log("这个月没有单子，结束。")
        return

    out_root = Path(out_dir)
    rows = []
    ok_count = fail_count = skip_count = comment_count = exist_count = 0

    for index, instance_id in enumerate(instance_ids, 1):
        try:
            detail = get_instance_detail(token, instance_id)
        except Exception as exc:
            log("[%d/%d] 读取失败：%s" % (index, len(instance_ids), exc))
            fail_count += 1
            continue

        title = detail.get("title") or "未命名审批"
        status = detail.get("status") or ""
        number = detail.get("businessId") or instance_id
        if args.status and status != args.status:
            skip_count += 1
            continue

        dept = pick_field(detail, DEPT_FIELD) or detail.get("originatorDeptName") or ""
        names = table_column(detail, "明细", args.name_field)
        folder_name = folder_name_for("_".join(names) if names else title, number)

        form_files = extract_form_attachments(detail)
        comment_files = extract_comment_attachments(detail)
        log("[%d/%d] %s  表单附件 %d 个，评论附件 %d 个" % (
            index, len(instance_ids), folder_name, len(form_files), len(comment_files)))

        folder = out_root / month / folder_name
        if not args.dry_run:
            folder.mkdir(parents=True, exist_ok=True)
            write_number_file(folder, detail, month, instance_id)

        comment_count += len(comment_files)

        for att in form_files + comment_files:
            file_name = safe_name(att["fileName"])
            dest = folder / file_name
            if args.dry_run:
                log("    - %s（来自：%s）" % (file_name, att["source"]))
                rows.append([month, folder_name, number, title, dept, instance_id, status,
                             file_name, "待下载", att["source"], str(dest)])
                continue

            if dest.exists() and dest.stat().st_size > 0:
                exist_count += 1
                log("    · %s（已存在，跳过）" % file_name)
                rows.append([month, folder_name, number, title, dept, instance_id, status,
                             file_name, "已存在", att["source"], str(dest)])
                continue

            try:
                uri = att["url"] if att.get("url") else get_download_uri(token, instance_id, att["fileId"])
                ok, size, err = download_file(uri, dest)
            except Exception as exc:
                ok, size, err = False, 0, str(exc)

            if ok:
                ok_count += 1
                tag = "  ← 评论附件" if att["source"].startswith("评论") else ""
                log("    √ %s（%.1f KB）%s" % (file_name, size / 1024, tag))
                rows.append([month, folder_name, number, title, dept, instance_id, status,
                             file_name, "成功", att["source"], str(dest)])
            else:
                fail_count += 1
                log("    × %s 失败：%s" % (file_name, err))
                rows.append([month, folder_name, number, title, dept, instance_id, status,
                             file_name, "失败", err, ""])

    out_root.mkdir(parents=True, exist_ok=True)
    report = out_root / ("审批附件清单_%s.csv" % time.strftime("%Y%m%d_%H%M"))
    with open(report, "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh)
        writer.writerow(["月份", "资料名称", "审批编号", "审批标题", "申请部门",
                         "实例ID", "状态", "附件名", "结果", "来源", "本地路径"])
        writer.writerows(rows)

    log("")
    log("完成：新下载 %d 个，已存在跳过 %d 个，失败 %d 个（其中评论附件 %d 个），跳过 %d 张单子。" % (
        ok_count, exist_count, fail_count, comment_count, skip_count))
    log("清单：%s" % report)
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
