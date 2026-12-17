# -*- coding: utf-8 -*-
"""安小护图片、文档和文本文件附件处理。"""

import asyncio
import base64
import mimetypes
import os
import re
import tempfile
import zipfile
import xml.etree.ElementTree as ET


MAX_ATTACHMENTS = 5
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_TEXT_BYTES = 2 * 1024 * 1024
MAX_DOCUMENT_BYTES = 16 * 1024 * 1024
MAX_TOTAL_BYTES = 16 * 1024 * 1024
MAX_TEXT_CHARS = 200_000
MAX_FOLDER_FILES = 200
MAX_FOLDER_TEXT_FILES = 20
MAX_ARCHIVE_XML_BYTES = 64 * 1024 * 1024
MAX_PDF_PAGES = 300
PDF_OCR_RENDER_WIDTH = 2200
PDF_OCR_NOTE = (
    "[扫描版 PDF，已使用 Windows 离线 OCR 识别，"
    "文字可能存在少量识别误差]"
)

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

DOCUMENT_EXTENSIONS = {
    ".pdf": "PDF",
    ".docx": "Word 文档",
    ".pptx": "PowerPoint 文档",
    ".odt": "OpenDocument 文档",
}

LEGACY_OFFICE_EXTENSIONS = {".doc", ".ppt", ".xls", ".wps"}


class AttachmentError(ValueError):
    pass


def format_size(size):
    size = max(0, int(size))
    if size >= 1024 * 1024:
        return "{:.1f} MB".format(size / (1024 * 1024))
    if size >= 1024:
        return "{:.1f} KB".format(size / 1024)
    return "{} B".format(size)


def load_attachment(path, cancel_check=None, defer_pdf=False):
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
    if extension in DOCUMENT_EXTENSIONS:
        if size > MAX_DOCUMENT_BYTES:
            raise AttachmentError(
                "{} 超过文档大小上限 {}。".format(
                    name, format_size(MAX_DOCUMENT_BYTES)))
        if extension == ".pdf" and defer_pdf:
            return {
                "kind": "document",
                "name": name,
                "path": path,
                "mime": "application/pdf",
                "size": size,
                "document_type": DOCUMENT_EXTENSIONS[extension],
                "text": "",
                "content_pending": True,
            }
        return _load_document(
            path, name, extension, size,
            cancel_check=cancel_check)
    if extension in LEGACY_OFFICE_EXTENSIONS:
        raise AttachmentError(
            "{} 是旧版 Office/WPS 格式。请先另存为 PDF、DOCX 或 PPTX 再上传。".format(name))
    if extension not in TEXT_EXTENSIONS:
        raise AttachmentError(
            "{} 暂不支持。可上传图片、PDF、Word、PowerPoint、OpenDocument、文本文件或文件夹。".format(
                name,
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


def _load_document(path, name, extension, size, cancel_check=None):
    document_type = DOCUMENT_EXTENSIONS[extension]
    try:
        if extension == ".pdf":
            text = _extract_pdf_text(
                path, name, cancel_check=cancel_check)
        else:
            with zipfile.ZipFile(path) as archive:
                if extension == ".docx":
                    text = _extract_docx_text(archive, name)
                elif extension == ".pptx":
                    text = _extract_pptx_text(archive, name)
                else:
                    text = _extract_odt_text(archive, name)
    except AttachmentError:
        raise
    except (
        zipfile.BadZipFile,
        KeyError,
        ET.ParseError,
        OSError,
        RuntimeError,
        ValueError,
    ) as exc:
        raise AttachmentError(
            "无法读取 {}：文件已损坏或格式不受支持。".format(name)) from exc
    text = _clean_document_text(text)
    if len(text) > MAX_TEXT_CHARS:
        text = text[:MAX_TEXT_CHARS] + "\n[内容过长，已截断]"
    if not text.strip():
        text = "（文档中没有可提取的文字。）"
    return {
        "kind": "document",
        "name": name,
        "path": path,
        "mime": mimetypes.guess_type(name)[0]
        or "application/octet-stream",
        "size": size,
        "document_type": document_type,
        "text": text,
    }


def _extract_pdf_text(path, name, cancel_check=None):
    from PySide6.QtPdf import QPdfDocument

    document = QPdfDocument()
    pdf_pages = []
    meaningful_chars = 0
    try:
        error = document.load(path)
        if error == QPdfDocument.Error.IncorrectPassword:
            raise AttachmentError(
                "{} 受密码保护，暂时无法读取。请先解除密码再上传。".format(name))
        if error != QPdfDocument.Error.None_:
            raise AttachmentError(
                "{} 不是可读取的 PDF，或文件已损坏。".format(name))
        total_pages = document.pageCount()
        page_count = min(total_pages, MAX_PDF_PAGES)
        if page_count <= 0:
            raise AttachmentError("{} 没有可读取的页面。".format(name))
        sections = []
        char_count = 0
        for page_index in range(page_count):
            if cancel_check and cancel_check():
                raise AttachmentError("附件读取已取消。")
            selection = document.getAllText(page_index)
            page_text = (
                selection.text()
                if selection is not None else "")
            if not page_text.strip():
                continue
            pdf_pages.append((page_index, page_text.strip()))
            meaningful_chars += _pdf_meaningful_chars(page_text)
            section = "--- 第 {} 页 ---\n{}".format(
                page_index + 1, page_text.strip())
            sections.append(section)
            char_count += len(section)
            if char_count >= MAX_TEXT_CHARS:
                break
        if meaningful_chars < _pdf_text_threshold(page_count):
            try:
                ocr_sections = _extract_scanned_pdf_text(
                    document, page_count, name,
                    cancel_check=cancel_check)
            except AttachmentError:
                if meaningful_chars < 120:
                    raise
            except Exception as exc:
                if meaningful_chars < 120:
                    raise AttachmentError(
                        "{} 是扫描版 PDF，离线 OCR 识别失败：{}".format(
                            name, exc)) from exc
            else:
                sections = ocr_sections
    finally:
        document.close()
    if not sections:
        raise AttachmentError(
            "{} 没有可提取的文字，离线 OCR 也没有识别出正文。".format(
                name))
    if total_pages > page_count:
        sections.append(
            "[PDF 页数过多，仅读取前 {} 页]".format(
                page_count))
    return "\n\n".join(sections)


def _pdf_meaningful_chars(text):
    value = re.sub(
        r"(?i)\b(?:https?://|www\.)\S+", "", str(text or ""))
    value = re.sub(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b", "", value)
    value = re.sub(r"^\s*\d+\s*$", "", value, flags=re.MULTILINE)
    return len(re.sub(r"[^0-9A-Za-z\u3400-\u9fff]", "", value))


def _pdf_text_threshold(page_count):
    if page_count <= 1:
        return 8
    return max(40, page_count * 8)


def _extract_scanned_pdf_text(
        document, page_count, name, cancel_check=None):
    try:
        import winrt.windows.graphics.imaging  # noqa: F401
        import winrt.windows.media.ocr  # noqa: F401
        import winrt.windows.storage  # noqa: F401
        import winrt.windows.storage.streams  # noqa: F401
    except ImportError as exc:
        raise AttachmentError(
            "{} 是扫描版 PDF，但 Windows 离线 OCR 组件不可用。".format(
                name)) from exc
    return asyncio.run(_recognize_pdf_pages(
        document, page_count, name, cancel_check))


async def _recognize_pdf_pages(
        document, page_count, name, cancel_check=None):
    from PySide6.QtCore import QSize
    from winrt.windows.globalization import Language
    from winrt.windows.graphics.imaging import BitmapDecoder
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage import FileAccessMode, StorageFile

    engine = OcrEngine.try_create_from_language(
        Language("zh-Hans-CN"))
    if engine is None:
        engine = OcrEngine.try_create_from_user_profile_languages()
    if engine is None:
        raise AttachmentError(
            "{} 是扫描版 PDF，但系统未安装可用的 OCR 语言包。".format(
                name))

    sections = [PDF_OCR_NOTE]
    char_count = 0
    for page_index in range(page_count):
        if cancel_check and cancel_check():
            raise AttachmentError("附件读取已取消。")
        point_size = document.pagePointSize(page_index)
        width = point_size.width()
        height = point_size.height()
        if width <= 0 or height <= 0:
            continue
        render_width = PDF_OCR_RENDER_WIDTH
        render_height = max(
            1, round(render_width * height / width))
        image = document.render(
            page_index, QSize(render_width, render_height))
        if image.isNull():
            continue
        descriptor, image_path = tempfile.mkstemp(
            prefix="anhu_pdf_ocr_", suffix=".png")
        os.close(descriptor)
        try:
            if not image.save(image_path, "PNG"):
                continue
            page_text = await _recognize_image(
                engine, BitmapDecoder, FileAccessMode,
                StorageFile, image_path)
        finally:
            try:
                os.remove(image_path)
            except OSError:
                pass
        page_text = _clean_ocr_text(page_text)
        if not page_text:
            continue
        section = "--- 第 {} 页（OCR） ---\n{}".format(
            page_index + 1, page_text)
        sections.append(section)
        char_count += len(section)
        if char_count >= MAX_TEXT_CHARS:
            break
    if len(sections) == 1:
        return []
    return sections


async def _recognize_image(
        engine, bitmap_decoder, file_access_mode, storage_file, path):
    source = await storage_file.get_file_from_path_async(path)
    stream = await source.open_async(file_access_mode.READ)
    try:
        decoder = await bitmap_decoder.create_async(stream)
        bitmap = await decoder.get_software_bitmap_async()
        result = await engine.recognize_async(bitmap)
        lines = getattr(result, "lines", None)
        if lines:
            return "\n".join(
                line.text for line in lines if line.text)
        return result.text
    finally:
        close = getattr(stream, "close", None)
        if callable(close):
            close()


def _clean_ocr_text(text):
    lines = []
    for raw_line in str(text or "").replace("\r", "\n").split("\n"):
        cleaned_line = re.sub(r"[ \t]+", " ", raw_line).strip()
        cleaned_line = re.sub(
            r"(?<=[\u3400-\u9fff]) +(?=[\u3400-\u9fff])",
            "", cleaned_line,
        )
        cleaned_line = re.sub(
            r"(?<=[\u3400-\u9fff]) +"
            r"(?=[，。；：、！？）》」』】])",
            "", cleaned_line,
        )
        cleaned_line = re.sub(
            r"(?<=[（《「『【]) +(?=[\u3400-\u9fff])",
            "", cleaned_line,
        )
        if not _pdf_meaningful_chars(cleaned_line):
            continue
        lines.append(cleaned_line)
    return "\n".join(lines)


def _read_zip_xml(archive, member, name):
    try:
        info = archive.getinfo(member)
    except KeyError as exc:
        raise AttachmentError(
            "{} 缺少必要内容：{}。".format(name, member)) from exc
    if info.file_size > MAX_ARCHIVE_XML_BYTES:
        raise AttachmentError(
            "{} 的文档内容过大，无法安全读取。".format(name))
    raw = archive.read(info)
    if len(raw) > MAX_ARCHIVE_XML_BYTES:
        raise AttachmentError(
            "{} 的文档内容过大，无法安全读取。".format(name))
    return raw


def _extract_docx_text(archive, name):
    members = archive.namelist()
    sections = [(
        "正文",
        _office_xml_text(_read_zip_xml(
            archive, "word/document.xml", name)),
    )]
    for prefix, label in (
        ("word/header", "页眉"),
        ("word/footer", "页脚"),
        ("word/footnotes", "脚注"),
        ("word/endnotes", "尾注"),
    ):
        for member in sorted(
                item for item in members
                if item.startswith(prefix) and item.endswith(".xml")):
            text = _office_xml_text(
                _read_zip_xml(archive, member, name))
            if text.strip():
                sections.append((label, text))
    return "\n\n".join(
        "--- {} ---\n{}".format(label, text)
        for label, text in sections if text.strip())


def _extract_pptx_text(archive, name):
    slides = sorted(
        (item for item in archive.namelist()
         if re.fullmatch(r"ppt/slides/slide\d+\.xml", item)),
        key=_natural_sort_key,
    )
    if not slides:
        raise AttachmentError(
            "{} 中没有找到可读取的幻灯片。".format(name))
    sections = []
    for index, member in enumerate(slides, start=1):
        text = _office_xml_text(
            _read_zip_xml(archive, member, name))
        if text.strip():
            sections.append(
                "--- 第 {} 张幻灯片 ---\n{}".format(index, text))
    return "\n\n".join(sections)


def _extract_odt_text(archive, name):
    return _odt_xml_text(_read_zip_xml(archive, "content.xml", name))


def _odt_xml_text(raw):
    """提取 ODF content.xml 文本；ODF 文本直接位于 text:p/text:span 等节点中。"""
    root = ET.fromstring(raw)
    output = []
    length = 0

    def append(text):
        nonlocal length
        if not text or length >= MAX_TEXT_CHARS + 10_000:
            return
        output.append(text)
        length += len(text)

    def walk(element):
        local_name = element.tag.rsplit("}", 1)[-1]
        if local_name == "annotation":
            return
        if local_name in {"p", "h"}:
            if output and not output[-1].endswith(("\n", "\t")):
                append("\n")
            append(element.text or "")
        elif local_name == "tab":
            append("\t")
        elif local_name == "line-break":
            append("\n")
        elif local_name == "s":
            try:
                spaces = max(1, int(element.get(
                    "{http://www.w3.org/XML/1998/namespace}space")
                    or element.get("c") or 1))
            except (TypeError, ValueError):
                spaces = 1
            append(" " * min(spaces, 20))
        else:
            append(element.text or "")
        for child in element:
            walk(child)
            append(child.tail or "")

    walk(root)
    return "".join(output)


def _office_xml_text(raw):
    root = ET.fromstring(raw)
    output = []
    length = 0
    for element in root.iter():
        local_name = element.tag.rsplit("}", 1)[-1]
        addition = ""
        if local_name == "t":
            addition = element.text or ""
        elif local_name in {"tab", "table-cell"}:
            addition = "\t"
        elif local_name in {"br", "cr", "line-break"}:
            addition = "\n"
        elif local_name in {"p", "tr", "table-row"}:
            addition = "\n"
        elif local_name == "s":
            try:
                spaces = max(1, int(element.get(
                    "{http://www.w3.org/XML/1998/namespace}space")
                    or element.get("c") or 1))
            except (TypeError, ValueError):
                spaces = 1
            addition = " " * min(spaces, 20)
        if addition:
            output.append(addition)
            length += len(addition)
            if length >= MAX_TEXT_CHARS + 10_000:
                break
    return "".join(output)


def _natural_sort_key(value):
    return [
        int(part) if part.isdigit() else part.lower()
        for part in re.split(r"(\d+)", str(value))
    ]


def _clean_document_text(text):
    text = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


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
        if item.get("kind") == "document":
            lines.append("- {} ({}，{})".format(
                item.get("name") or "未命名文档",
                item.get("document_type") or "文档",
                format_size(item.get("size", 0)),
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
        if kind == "document":
            display["document_type"] = str(
                item.get("document_type") or "文档")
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
        elif item.get("kind") in ("text", "document"):
            content = str(item.get("text") or "")
            truncated = ""
            if len(content) > MAX_TEXT_CHARS:
                content = content[:MAX_TEXT_CHARS]
                truncated = "\n[内容过长，已截断]"
            label = (
                "文档"
                if item.get("kind") == "document"
                else "文件")
            parts.append({
                "type": "text",
                "text": "{}：{}\n{}\n[{}结束]{}".format(
                    label,
                    item.get("name") or "未命名文件",
                    content,
                    label,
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
