# -*- coding: utf-8 -*-
"""安小护图片和文本文件附件处理。"""

import base64
import mimetypes
import os


MAX_ATTACHMENTS = 5
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_TEXT_BYTES = 2 * 1024 * 1024
MAX_TOTAL_BYTES = 16 * 1024 * 1024
MAX_TEXT_CHARS = 200_000
MAX_FOLDER_FILES = 200
MAX_FOLDER_TEXT_FILES = 20

IMAGE_EXTENSIONS = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
}

TEXT_EXTENSIONS = {
    ".txt", ".md", ".markdown", ".json", ".xml", ".html", ".htm",
    ".css", ".js", ".jsx", ".ts", ".tsx", ".py", ".java", ".c",
    ".h", ".cpp", ".hpp", ".cs", ".go", ".rs", ".sql", ".log",
    ".csv", ".yaml", ".yml", ".ini", ".cfg", ".conf", ".toml",
    ".sh", ".ps1", ".bat", ".cmd", ".tex",
}


class AttachmentError(ValueError):
    pass


def format_size(size):
    size = max(0, int(size))
    if size >= 1024 * 1024:
        return "{:.1f} MB".format(size / (1024 * 1024))
    if size >= 1024:
        return "{:.1f} KB".format(size / 1024)
    return "{} B".format(size)


def load_attachment(path):
    path = os.path.abspath(os.fspath(path))
    if os.path.isdir(path):
        return _load_folder(path)
    if not os.path.isfile(path):
        raise AttachmentError("文件不存在：{}".format(path))
    name = os.path.basename(path)
    extension = os.path.splitext(name)[1].lower()
    size = os.path.getsize(path)
    if extension in IMAGE_EXTENSIONS:
        if size > MAX_IMAGE_BYTES:
            raise AttachmentError(
                "{} 超过图片大小上限 {}。".format(
                    name, format_size(MAX_IMAGE_BYTES)))
        with open(path, "rb") as stream:
            data = stream.read()
        return {
            "kind": "image",
            "name": name,
            "path": path,
            "mime": IMAGE_EXTENSIONS[extension],
            "size": size,
            "data": data,
        }
    if extension not in TEXT_EXTENSIONS:
        raise AttachmentError(
            "{} 暂不支持。可上传图片或 {}。".format(
                name,
                "、".join(sorted(TEXT_EXTENSIONS)),
            ))
    if size > MAX_TEXT_BYTES:
        raise AttachmentError(
            "{} 超过文本文件大小上限 {}。".format(
                name, format_size(MAX_TEXT_BYTES)))
    with open(path, "rb") as stream:
        raw = stream.read()
    text = None
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise AttachmentError(
            "{} 无法按 UTF-8 或 GB18030 解码。".format(name))
    return {
        "kind": "text",
        "name": name,
        "path": path,
        "mime": mimetypes.guess_type(name)[0] or "text/plain",
        "size": size,
        "text": text,
    }


def _load_folder(path):
    name = os.path.basename(path.rstrip("\\/")) or path
    skip_dirs = {
        ".git", ".idea", "__pycache__", "node_modules", ".venv",
        "venv", "build", "dist",
    }
    entries = []
    text_sections = []
    text_files = 0
    text_chars = 0
    total = 0

    def walk(folder, relative=""):
        nonlocal text_files, text_chars, total
        try:
            children = sorted(
                os.scandir(folder),
                key=lambda item: (not item.is_dir(), item.name.lower()),
            )
        except OSError:
            return
        for child in children:
            if len(entries) >= MAX_FOLDER_FILES:
                return
            if child.is_symlink():
                continue
            rel = (
                "{}/{}".format(relative, child.name)
                if relative else child.name
            )
            if child.is_dir():
                if child.name.lower() in skip_dirs:
                    continue
                entries.append(rel + "/")
                walk(child.path, rel)
                continue
            try:
                size = child.stat().st_size
            except OSError:
                size = 0
            total += size
            entries.append(
                "{} ({})".format(rel, format_size(size)))
            extension = os.path.splitext(child.name)[1].lower()
            if (
                extension in TEXT_EXTENSIONS
                and text_files < MAX_FOLDER_TEXT_FILES
            ):
                try:
                    with open(child.path, "rb") as stream:
                        raw = stream.read(MAX_TEXT_BYTES + 1)
                except OSError:
                    continue
                if len(raw) > MAX_TEXT_BYTES:
                    continue
                text = None
                for encoding in ("utf-8-sig", "utf-8", "gb18030"):
                    try:
                        text = raw.decode(encoding)
                        break
                    except UnicodeDecodeError:
                        continue
                if text is None:
                    continue
                remaining = MAX_TEXT_CHARS - text_chars
                if remaining <= 0:
                    continue
                text = text[:remaining]
                text_chars += len(text)
                text_files += 1
                text_sections.append(
                    "--- {} ---\n{}\n".format(rel, text))

    walk(path)
    if not entries:
        raise AttachmentError("文件夹为空或无法读取：{}".format(path))
    tree_text = "目录结构：\n" + "\n".join(entries)
    if len(entries) >= MAX_FOLDER_FILES:
        tree_text += "\n...（文件过多，仅显示前 {} 项）".format(
            MAX_FOLDER_FILES)
    text = tree_text
    if text_sections:
        text += "\n\n可读文本内容：\n" + "\n".join(text_sections)
    return {
        "kind": "folder",
        "name": name,
        "path": path,
        "mime": "inode/directory",
        "size": len(text.encode("utf-8")),
        "text": text,
        "entry_count": len(entries),
        "source_size": total,
    }


def attachment_summary(attachments):
    attachments = list(attachments or [])
    if not attachments:
        return ""
    lines = ["附件："]
    for item in attachments:
        if item.get("kind") == "folder":
            lines.append("- {} (文件夹，{} 项)".format(
                item.get("name") or "未命名文件夹",
                item.get("entry_count", 0),
            ))
            continue
        lines.append("- {} ({})".format(
            item.get("name") or "未命名文件",
            format_size(item.get("size", 0)),
        ))
    return "\n".join(lines)


def attachment_display_items(attachments, request_content=None):
    """返回可持久化、可重建界面的附件元数据。"""
    attachments = [
        item for item in list(attachments or [])
        if isinstance(item, dict)
    ]
    image_urls = []
    if isinstance(request_content, list):
        for part in request_content:
            if not isinstance(part, dict):
                continue
            image_url = part.get("image_url")
            if not isinstance(image_url, dict):
                continue
            url = image_url.get("url")
            if isinstance(url, str) and url.startswith("data:image/"):
                image_urls.append(url)

    items = []
    image_index = 0
    for item in attachments:
        kind = str(item.get("kind") or "file")
        display = {
            "kind": kind,
            "name": str(item.get("name") or "未命名附件"),
            "path": str(item.get("path") or ""),
            "mime": str(item.get("mime") or ""),
            "size": max(0, int(item.get("size") or 0)),
        }
        if kind == "folder":
            display["entry_count"] = max(
                0, int(item.get("entry_count") or 0))
            display["source_size"] = max(
                0, int(item.get("source_size") or 0))
        if kind == "image":
            if (
                item.get("data_url")
                and str(item["data_url"]).startswith("data:image/")
            ):
                display["data_url"] = str(item["data_url"])
            elif image_index < len(image_urls):
                display["data_url"] = image_urls[image_index]
            image_index += 1
        items.append(display)
    return items


def build_user_content(text, attachments):
    text = str(text or "").strip()
    attachments = list(attachments or [])
    if not attachments:
        return text
    parts = []
    if text:
        parts.append({"type": "text", "text": text})
    else:
        parts.append({"type": "text", "text": "请查看以下附件。"})
    for item in attachments:
        if item.get("kind") == "image":
            encoded = base64.b64encode(item["data"]).decode("ascii")
            parts.append({
                "type": "image_url",
                "image_url": {
                    "url": "data:{};base64,{}".format(
                        item.get("mime") or "image/png",
                        encoded,
                    ),
                },
            })
        elif item.get("kind") == "text":
            content = str(item.get("text") or "")
            truncated = ""
            if len(content) > MAX_TEXT_CHARS:
                content = content[:MAX_TEXT_CHARS]
                truncated = "\n[内容过长，已截断]"
            parts.append({
                "type": "text",
                "text": "文件：{}\n{}\n[文件结束]{}".format(
                    item.get("name") or "未命名文件",
                    content,
                    truncated,
                ),
            })
        elif item.get("kind") == "folder":
            content = str(item.get("text") or "")
            truncated = ""
            if len(content) > MAX_TEXT_CHARS:
                content = content[:MAX_TEXT_CHARS]
                truncated = "\n[内容过长，已截断]"
            parts.append({
                "type": "text",
                "text": "文件夹：{}\n{}\n[文件夹结束]{}".format(
                    item.get("name") or "未命名文件夹",
                    content,
                    truncated,
                ),
            })
    return parts
