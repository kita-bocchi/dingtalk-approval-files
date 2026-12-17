# -*- coding: utf-8 -*-
"""一键更新助手：用 Python 从 GitHub 或国内加速镜像下载最新版本并覆盖程序文件。

由「一键更新.bat」调用，也可以单独运行：python update_helper.py
更新只替换程序文件，不会改动 config.ini、缓存和审批附件。
"""

import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

try:
    import requests
except ImportError:
    print("缺少组件 requests，请先双击「一键安装环境.bat」。")
    sys.exit(1)

REPO = "kita-bocchi/dingtalk-approval-files"
BRANCH = "main"
GH = "https://github.com/%s/archive/refs/heads/%s.zip" % (REPO, BRANCH)
SOURCES = [
    ("GitHub 直连", GH),
    ("codeload 直连", "https://codeload.github.com/%s/zip/refs/heads/%s" % (REPO, BRANCH)),
    ("ghfast.top 镜像", "https://ghfast.top/" + GH),
    ("gh-proxy.com 镜像", "https://gh-proxy.com/" + GH),
    ("ghproxy.net 镜像", "https://ghproxy.net/" + GH),
    ("ghproxy.cc 镜像", "https://ghproxy.cc/" + GH),
    ("github.moeyy.xyz 镜像", "https://github.moeyy.xyz/" + GH),
]
# 这些本地数据不允许被覆盖
PROTECTED = {"config.ini", "dd_cache.json", "dd_token_cache.json", "审批附件"}
# 正在运行的批处理自己，不覆盖
SKIP_COPY = {"一键更新.bat"}


def log(text):
    print(text, flush=True)


def check_zip(path):
    """确认下载到的是完整可用的 zip 压缩包。"""
    try:
        size = path.stat().st_size
    except OSError:
        return False, "文件不存在"
    if size < 10000:
        return False, "下载内容太小（%d 字节）" % size
    try:
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
            if not names:
                return False, "压缩包是空的"
            if zf.testzip():
                return False, "压缩包校验失败"
    except (zipfile.BadZipFile, OSError) as exc:
        return False, "不是有效的压缩包：%s" % exc
    return True, ""


def download(url, dest):
    headers = {"User-Agent": "dingtalk-approval-files-updater"}
    try:
        with requests.get(url, stream=True, timeout=(10, 40), headers=headers) as resp:
            if resp.status_code != 200:
                return False, "HTTP %s" % resp.status_code
            total = 0
            with open(dest, "wb") as fh:
                for chunk in resp.iter_content(chunk_size=65536):
                    if chunk:
                        fh.write(chunk)
                        total += len(chunk)
                        if total > 100 * 1024 * 1024:
                            return False, "文件超过 100MB，已中止"
    except Exception as exc:
        return False, str(exc).splitlines()[0][:120]
    return check_zip(dest)


def find_source_root(extract_dir):
    items = [p for p in extract_dir.iterdir() if p.is_dir()]
    if len(items) == 1:
        return items[0]
    return extract_dir


def install(src_root, dest_dir):
    copied = 0
    for item in src_root.rglob("*"):
        rel = item.relative_to(src_root)
        if not rel.parts or rel.parts[0] in PROTECTED:
            continue
        if len(rel.parts) == 1 and rel.parts[0] in SKIP_COPY:
            continue
        target = dest_dir / rel
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(item), str(target))
        copied += 1
    return copied


def main():
    dest_dir = Path(__file__).resolve().parent
    work_dir = Path(tempfile.mkdtemp(prefix="dd_update_"))
    zip_path = work_dir / "latest.zip"
    extract_dir = work_dir / "extract"
    extract_dir.mkdir(parents=True, exist_ok=True)

    zip_ok = False
    try:
        for index, (name, url) in enumerate(SOURCES, 1):
            log("  [%d/%d] 尝试 %s ..." % (index, len(SOURCES), name))
            try:
                if zip_path.exists():
                    zip_path.unlink()
            except OSError:
                pass
            ok, reason = download(url, zip_path)
            if not ok:
                log("        失败：%s" % reason)
                continue
            log("        下载成功（%.1f KB）" % (zip_path.stat().st_size / 1024.0))
            zip_ok = True
            break

        if not zip_ok:
            log("")
            log("更新失败：GitHub 直连和所有国内镜像都没下载成功，请检查网络后重试。")
            return 1

        with zipfile.ZipFile(zip_path) as zf:
            base = str(extract_dir.resolve())
            for info in zf.infolist():
                target = (extract_dir / info.filename).resolve()
                if not str(target).startswith(base):
                    log("压缩包内有异常路径，已拒绝解压：%s" % info.filename)
                    return 1
            zf.extractall(str(extract_dir))

        src_root = find_source_root(extract_dir)
        copied = install(src_root, dest_dir)
        if copied == 0:
            log("更新失败：压缩包里没有可更新的程序文件。")
            return 1
        log("")
        log("  更新完成，已更新 %d 个文件，程序文件已是最新版本。" % copied)
        log("  提醒：config.ini、缓存和已下载的审批附件都没有改动。")
        return 0
    finally:
        shutil.rmtree(str(work_dir), ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
