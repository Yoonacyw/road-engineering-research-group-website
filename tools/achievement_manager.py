"""课题组网站内容附件管理器。

仅监听本机 127.0.0.1。管理员上传附件后提取可识别的元数据，
经人工确认后保存成果或学术动态，并同步到对应公开页面。
"""

from __future__ import annotations

import argparse
import hmac
import hashlib
import html
import io
import json
import mimetypes
import os
import re
import shutil
import threading
import unicodedata
import uuid
import webbrowser
import zipfile
from datetime import datetime
from email import policy
from email.parser import BytesParser
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urlparse
from urllib.request import Request, urlopen
from xml.etree import ElementTree

from admin_cloud import (
    CloudConfig,
    GitHubError,
    GitHubRepository,
    LoginRateLimiter,
    create_session_cookie,
    session_username,
    verify_password,
)

try:
    from pypdf import PdfReader
except ImportError as exc:
    raise SystemExit(
        "缺少 pypdf。请在 PyCharm 当前解释器中安装 pypdf，"
        "或使用“启动成果管理器.bat”启动。"
    ) from exc

try:
    import pdfplumber
except ImportError:
    pdfplumber = None


ROOT = Path(__file__).resolve().parents[1]
DATA_FILE = ROOT / "data" / "achievements.json"
PDF_ROOT = ROOT / "files" / "achievements"
INCOMING_ROOT = ROOT / "incoming-achievements"
INCOMING_NEWS_ROOT = ROOT / "incoming-news"
PUBLICATIONS_FILE = ROOT / "publications.html"
NEWS_DATA_FILE = ROOT / "data" / "news.json"
NEWS_FILE_ROOT = ROOT / "files" / "news"
NEWS_PAGE_FILE = ROOT / "news.html"
MEMBER_DATA_FILE = ROOT / "data" / "members.json"
MEMBER_PHOTO_ROOT = ROOT / "images" / "members" / "uploads"
MEMBERS_PAGE_FILE = ROOT / "members.html"
ACHIEVEMENT_AUTO_START_MARKER = (
    "<!-- ===== 自动成果记录：由 data/achievements.json 同步 ===== -->"
)
ACHIEVEMENT_END_MARKER = (
    "<!-- ===== 成果条目：编辑到这里结束 ===== -->"
)
NEWS_AUTO_START_MARKER = (
    "<!-- ===== 自动学术动态：由 data/news.json 同步 ===== -->"
)
NEWS_AUTO_END_MARKER = "<!-- ===== 自动学术动态：同步到这里结束 ===== -->"
MEMBER_AUTO_START_MARKER = (
    "<!-- ===== 自动成员目录：由 data/members.json 同步 ===== -->"
)
MEMBER_AUTO_END_MARKER = "<!-- ===== 自动成员目录：同步到这里结束 ===== -->"
MAX_UPLOAD_BYTES = 80 * 1024 * 1024
VALID_TYPES = {
    "project",
    "paper",
    "intellectual-property",
    "award",
}
TYPE_LABELS = {
    "project": "科研与教改项目",
    "paper": "学术论文",
    "intellectual-property": "专利与软件著作权",
    "award": "竞赛与科研奖励",
}
VALID_NEWS_TYPES = {
    "meeting",
    "conference",
    "lecture",
    "project",
    "team",
    "other",
}
NEWS_TYPE_LABELS = {
    "meeting": "组会",
    "conference": "学术会议",
    "lecture": "学术报告",
    "project": "项目进展",
    "team": "团队活动",
    "other": "学术动态",
}
NEWS_ALLOWED_SUFFIXES = {
    ".pdf",
    ".docx",
    ".txt",
    ".md",
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
}
NEWS_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
VALID_MEMBER_CATEGORIES = {"faculty", "postdoc", "student", "alumni"}
MEMBER_CATEGORY_LABELS = {
    "faculty": "教师团队",
    "postdoc": "博士后",
    "student": "在校学生",
    "alumni": "毕业成员",
}
MEMBER_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
REVIEW_FIELDS = (
    "type",
    "year",
    "title",
    "authors",
    "journal",
    "citation",
    "doi",
)
NEWS_REVIEW_FIELDS = (
    "category",
    "date",
    "title",
    "summary",
)
DOI_PATTERN = re.compile(
    r"\b10\.\d{4,9}/[-._;()/:A-Z0-9]+",
    flags=re.IGNORECASE,
)
YEAR_PATTERN = re.compile(r"\b(?:19|20)\d{2}\b")
CONTENT_WRITE_LOCK = threading.Lock()
CLOUD_CONFIG: CloudConfig | None = None
CLOUD_REPOSITORY: GitHubRepository | None = None
LOGIN_RATE_LIMITER = LoginRateLimiter()
CLOUD_ALLOWED_STATIC_FILES = {
    "/admin-login.html",
    "/admin-dashboard.html",
    "/achievement-manager.html",
    "/members-manager.html",
    "/news-manager.html",
    "/CSS/achievement-manager.css",
    "/JS/admin-login.js",
    "/JS/admin-dashboard.js",
    "/JS/achievement-manager.js",
    "/JS/members-manager.js",
    "/JS/news-manager.js",
}


def ensure_storage() -> None:
    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    PDF_ROOT.mkdir(parents=True, exist_ok=True)
    NEWS_FILE_ROOT.mkdir(parents=True, exist_ok=True)
    MEMBER_PHOTO_ROOT.mkdir(parents=True, exist_ok=True)
    if not DATA_FILE.exists():
        DATA_FILE.write_text("[]\n", encoding="utf-8")
    if not NEWS_DATA_FILE.exists():
        NEWS_DATA_FILE.write_text("[]\n", encoding="utf-8")
    if not MEMBER_DATA_FILE.exists():
        MEMBER_DATA_FILE.write_text("[]\n", encoding="utf-8")


def load_achievements() -> list[dict[str, Any]]:
    ensure_storage()
    try:
        data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise ValueError("data/achievements.json 无法读取或格式不正确") from exc
    if not isinstance(data, list):
        raise ValueError("data/achievements.json 顶层必须是数组")
    return data


def save_achievements(records: list[dict[str, Any]]) -> None:
    ensure_storage()
    temporary = DATA_FILE.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps(records, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(DATA_FILE)


def load_news() -> list[dict[str, Any]]:
    ensure_storage()
    try:
        data = json.loads(NEWS_DATA_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise ValueError("data/news.json 无法读取或格式不正确") from exc
    if not isinstance(data, list):
        raise ValueError("data/news.json 顶层必须是数组")
    return data


def save_news(records: list[dict[str, Any]]) -> None:
    ensure_storage()
    temporary = NEWS_DATA_FILE.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps(records, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(NEWS_DATA_FILE)


def load_members() -> list[dict[str, Any]]:
    ensure_storage()
    try:
        data = json.loads(MEMBER_DATA_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise ValueError("data/members.json 无法读取或格式不正确") from exc
    if not isinstance(data, list):
        raise ValueError("data/members.json 顶层必须是数组")
    return data


def save_members(records: list[dict[str, Any]]) -> None:
    ensure_storage()
    temporary = MEMBER_DATA_FILE.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps(records, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(MEMBER_DATA_FILE)


def member_sort_key(record: dict[str, Any]) -> tuple[int, str, str]:
    try:
        order = int(record.get("order", 9999))
    except (TypeError, ValueError):
        order = 9999
    return order, str(record.get("name", "")), str(record.get("id", ""))


def member_card_html(record: dict[str, Any], indent: str) -> str:
    classes = "member-card unified-member-card"
    if bool(record.get("example")):
        classes += " example-member-card"
    photo = str(record.get("photo", "")).strip()
    name = html.escape(str(record.get("name", "")))
    role = html.escape(str(record.get("role", "")))
    affiliation = html.escape(str(record.get("affiliation", "")))
    title = html.escape(str(record.get("title", "")))
    summary = html.escape(str(record.get("summary", "")))
    record_id = html.escape(str(record.get("id", "")), quote=True)
    if photo:
        photo_markup = (
            f'<div class="member-photo-wrap"><img class="member-photo" '
            f'src="{html.escape(photo, quote=True)}" alt="{name}"></div>'
        )
    else:
        photo_markup = '<div class="member-photo-wrap is-missing"></div>'
    summary_class = "member-description"
    if bool(record.get("example")):
        summary_class += " example-description"
    raw_tags = record.get("tags", [])
    tags = raw_tags if isinstance(raw_tags, list) else []
    tag_markup = "".join(
        f"<span>{html.escape(str(tag))}</span>"
        for tag in tags
        if str(tag).strip()
    )
    lines = [
            f'{indent}<article class="{classes}" data-member-id="{record_id}">',
            f"{indent}    {photo_markup}",
            f'{indent}    <div class="member-detail">',
            f'{indent}        <span class="member-role">{role}</span>',
            f"{indent}        <h3>{name}</h3>",
    ]
    if affiliation:
        lines.append(
            f'{indent}        <p class="member-affiliation">{affiliation}</p>'
        )
    if title:
        lines.append(f'{indent}        <p class="member-title">{title}</p>')
    lines.extend(
        [
            f'{indent}        <p class="{summary_class}">{summary}</p>',
            f'{indent}        <div class="tag-list">{tag_markup}</div>',
            f"{indent}    </div>",
            f"{indent}</article>",
        ]
    )
    return "\n".join(lines)


def member_simple_section_html(
    section_id: str,
    eyebrow: str,
    title: str,
    description: str,
    records: list[dict[str, Any]],
) -> str:
    indent = " " * 16
    card_indent = indent + " " * 8
    cards = "\n\n".join(
        member_card_html(record, card_indent)
        for record in sorted(records, key=member_sort_key)
    )
    return "\n".join(
        [
            f'{indent}<section class="members-content-section" id="{section_id}">',
            f'{indent}    <div class="members-section-heading">',
            f"{indent}        <div>",
            f'{indent}            <span class="eyebrow">{eyebrow}</span>',
            f"{indent}            <h2>{title}</h2>",
            f"{indent}        </div>",
            f"{indent}        <p>{description}</p>",
            f"{indent}    </div>",
            f'{indent}    <div class="member-grid supervisor-grid">',
            cards,
            f"{indent}    </div>",
            f"{indent}</section>",
        ]
    )


def member_year_section_html(
    category: str,
    section_id: str,
    eyebrow: str,
    title: str,
    description: str,
    records: list[dict[str, Any]],
) -> str:
    indent = " " * 16
    directory_id = "current-student-directory" if category == "student" else "alumni-directory"
    year_suffix = "级" if category == "student" else "届"
    filter_label = "入学年份" if category == "student" else "毕业年份"
    empty_text = "暂无在校学生信息。" if category == "student" else "暂无毕业成员信息。"
    years = sorted(
        {str(record.get("year", "")).strip() for record in records if str(record.get("year", "")).strip()},
        reverse=True,
    )
    buttons = [
        f'{indent}        <button class="year-filter-button is-active" type="button" data-year-filter="all" aria-pressed="true">全部</button>'
    ]
    for year in years:
        safe_year = html.escape(year, quote=True)
        buttons.append(
            f'{indent}        <button class="year-filter-button" type="button" data-year-filter="{safe_year}" aria-pressed="false">{html.escape(year)}{year_suffix}</button>'
        )
    groups = []
    for year in years:
        safe_year = html.escape(year, quote=True)
        year_records = [
            record for record in records if str(record.get("year", "")).strip() == year
        ]
        cards = "\n\n".join(
            member_card_html(record, indent + " " * 12)
            for record in sorted(year_records, key=member_sort_key)
        )
        groups.append(
            "\n".join(
                [
                    f'{indent}        <section class="member-year-group" id="{category}-year-{safe_year}" data-year-group="{safe_year}">',
                    f'{indent}            <div class="member-year-heading">',
                    f'{indent}                <h3 class="year-heading-title"><span class="year-number">{html.escape(year)}</span><span class="year-unit">{year_suffix}</span></h3>',
                    f'{indent}                <span class="member-year-count" data-year-count>{len(year_records)} 人</span>',
                    f"{indent}            </div>",
                    f'{indent}            <div class="member-grid year-member-grid">',
                    cards,
                    f"{indent}            </div>",
                    f"{indent}        </section>",
                ]
            )
        )
    return "\n".join(
        [
            f'{indent}<section class="members-content-section" id="{section_id}">',
            f'{indent}    <div class="members-section-heading">',
            f"{indent}        <div>",
            f'{indent}            <span class="eyebrow">{eyebrow}</span>',
            f"{indent}            <h2>{title}</h2>",
            f"{indent}        </div>",
            f"{indent}        <p>{description}</p>",
            f"{indent}    </div>",
            f'{indent}    <div class="year-filter" data-filter-for="{directory_id}" aria-label="按{filter_label}筛选{title}">',
            f'{indent}        <span class="year-filter-label">{filter_label}</span>',
            *buttons,
            f"{indent}    </div>",
            f'{indent}    <div id="{directory_id}" data-member-directory>',
            *groups,
            f'{indent}        <div class="directory-empty" hidden>{empty_text}</div>',
            f"{indent}    </div>",
            f"{indent}</section>",
        ]
    )


def render_members_page(source: str, records: list[dict[str, Any]]) -> str:
    start = source.find(MEMBER_AUTO_START_MARKER)
    end = source.find(MEMBER_AUTO_END_MARKER)
    if start < 0 or end < 0 or end <= start:
        raise ValueError("members.html 中缺少自动成员目录标记")
    grouped = {
        category: [
            record for record in records if str(record.get("category", "")) == category
        ]
        for category in VALID_MEMBER_CATEGORIES
    }
    content = "\n\n".join(
        [
            '            <div class="members-content">',
            member_simple_section_html(
                "faculty",
                "Faculty",
                "教师团队",
                "负责研究方向凝练、科研项目组织、研究生培养与学术合作。",
                grouped["faculty"],
            ),
            member_simple_section_html(
                "postdocs",
                "Postdoctoral Researchers",
                "博士后",
                "围绕重点研究方向开展独立研究、项目协同与学术交流。",
                grouped["postdoc"],
            ),
            member_year_section_html(
                "student",
                "students",
                "Current Students",
                "在校学生",
                "按入学年份组织博士、硕士与本科科研成员，便于查询培养阶段和研究方向。",
                grouped["student"],
            ),
            member_year_section_html(
                "alumni",
                "alumni",
                "Alumni",
                "毕业成员",
                "按毕业年份记录成员在课题组的研究经历与后续发展。",
                grouped["alumni"],
            ),
            "            </div>",
        ]
    )
    return (
        source[: start + len(MEMBER_AUTO_START_MARKER)]
        + "\n"
        + content
        + "\n            "
        + source[end:]
    )


def sync_members_to_page(records: list[dict[str, Any]]) -> None:
    if not MEMBERS_PAGE_FILE.exists():
        raise ValueError("找不到 members.html")
    source = MEMBERS_PAGE_FILE.read_text(encoding="utf-8")
    updated = render_members_page(source, records)
    MEMBERS_PAGE_FILE.write_text(updated, encoding="utf-8")


def achievement_html(record: dict[str, Any]) -> str:
    """把一个成果记录生成可直接编辑的静态 HTML。"""
    indent = " " * 20
    inner = indent + " " * 4
    detail = inner + " " * 4
    value_indent = detail + " " * 4

    record_id = html.escape(str(record["id"]), quote=True)
    year = html.escape(str(record["year"]), quote=True)
    achievement_type = html.escape(str(record["type"]), quote=True)
    type_label = html.escape(
        TYPE_LABELS.get(str(record["type"]), "其他成果")
    )
    title = html.escape(str(record["title"]))

    lines = [
        (
            f'{indent}<article class="achievement-record" '
            f'data-achievement-record data-achievement-id="{record_id}" '
            f'data-year="{year}" data-type="{achievement_type}">'
        ),
        f'{inner}<div class="record-meta">',
        f'{detail}<span class="record-year">{year}</span>',
        f'{detail}<span class="record-type">{type_label}</span>',
        f"{inner}</div>",
        f'{inner}<div class="record-content">',
        f"{detail}<h3>{title}</h3>",
    ]

    author_line = str(record.get("authorLine", "")).strip()
    if author_line:
        lines.append(
            f'{detail}<p class="record-author-line">'
            f"{html.escape(author_line)}</p>"
        )

    bibliography: list[tuple[str, str, str]] = []
    for label, key in (
        ("作者", "authors"),
        ("期刊", "journal"),
        ("卷期页码", "citation"),
    ):
        value = str(record.get(key, "")).strip()
        if value:
            bibliography.append((label, value, ""))

    doi = str(record.get("doi", "")).strip()
    if doi:
        doi_href = (
            doi
            if doi.startswith(("http://", "https://"))
            else f"https://doi.org/{doi}"
        )
        bibliography.append(("DOI", doi, doi_href))

    if bibliography:
        lines.append(f'{detail}<div class="record-bibliography">')
        for label, value, href in bibliography:
            item_class = (
                "bibliography-item doi-item"
                if label == "DOI"
                else "bibliography-item"
            )
            lines.extend(
                [
                    f'{value_indent}<div class="{item_class}">',
                    (
                        f'{value_indent}    <span '
                        f'class="bibliography-label">'
                        f"{html.escape(label)}</span>"
                    ),
                    (
                        f'{value_indent}    <span '
                        f'class="bibliography-value">'
                    ),
                ]
            )
            if href:
                lines.append(
                    f'{value_indent}        <a '
                    f'class="bibliography-link" '
                    f'href="{html.escape(href, quote=True)}" '
                    f'target="_blank" rel="noopener noreferrer">'
                    f"{html.escape(value)}</a>"
                )
            else:
                lines.append(
                    f"{value_indent}        {html.escape(value)}"
                )
            lines.extend(
                [
                    f"{value_indent}    </span>",
                    f"{value_indent}</div>",
                ]
            )
        lines.append(f"{detail}</div>")

    pdf_path = str(record.get("pdf", "")).strip()
    if pdf_path:
        escaped_pdf = html.escape(pdf_path, quote=True)
        download_name = html.escape(
            str(record.get("originalFilename", "achievement.pdf")),
            quote=True,
        )
        lines.extend(
            [
                f'{detail}<div class="record-actions">',
                (
                    f'{value_indent}<a class="record-file-button '
                    f'record-file-button-primary" href="{escaped_pdf}" '
                    f'target="_blank" rel="noopener noreferrer">'
                    "在线浏览 PDF</a>"
                ),
                (
                    f'{value_indent}<a class="record-file-button '
                    f'record-file-button-secondary" href="{escaped_pdf}" '
                    f'download="{download_name}">下载 PDF</a>'
                ),
                f"{detail}</div>",
            ]
        )

    lines.extend(
        [
            f"{inner}</div>",
            f"{indent}</article>",
        ]
    )
    return "\n".join(lines)


def render_achievements_page(
    source: str,
    records: list[dict[str, Any]],
) -> str:
    """在给定页面源码中完整重建自动成果区，并返回新源码。"""
    if ACHIEVEMENT_AUTO_START_MARKER not in source:
        raise ValueError("publications.html 中缺少自动成果起始标记")
    if ACHIEVEMENT_END_MARKER not in source:
        raise ValueError("publications.html 中缺少成果结束标记")

    start_position = source.index(ACHIEVEMENT_AUTO_START_MARKER)
    end_position = source.index(
        ACHIEVEMENT_END_MARKER,
        start_position,
    )
    start_line = source.rfind("\n", 0, start_position) + 1
    end_line_break = source.find("\n", end_position)
    end_line = len(source) if end_line_break < 0 else end_line_break

    indent = " " * 20
    blocks = "\n\n".join(achievement_html(record) for record in records)
    replacement_lines = [
        f"{indent}{ACHIEVEMENT_AUTO_START_MARKER}",
    ]
    if blocks:
        replacement_lines.extend(["", blocks, ""])
    replacement_lines.append(f"{indent}{ACHIEVEMENT_END_MARKER}")
    replacement = "\n".join(replacement_lines)
    updated = source[:start_line] + replacement + source[end_line:]

    return updated


def sync_achievements_to_publications(
    records: list[dict[str, Any]],
) -> None:
    """用 JSON 数据完整重建 publications.html 的自动成果区。"""
    if not PUBLICATIONS_FILE.exists():
        raise ValueError("找不到 publications.html")
    source = PUBLICATIONS_FILE.read_text(encoding="utf-8")
    updated = render_achievements_page(source, records)
    temporary = PUBLICATIONS_FILE.with_suffix(".html.tmp")
    temporary.write_text(updated, encoding="utf-8")
    temporary.replace(PUBLICATIONS_FILE)


def insert_achievement_into_publications(
    record: dict[str, Any],
) -> None:
    """兼容本地管理器：保存后同步全部自动成果。"""
    del record
    sync_achievements_to_publications(load_achievements())


def news_date_label(record: dict[str, Any]) -> str:
    display_label = str(record.get("displayLabel", "")).strip()
    if display_label:
        return display_label
    news_type = NEWS_TYPE_LABELS.get(
        str(record.get("category", "other")),
        NEWS_TYPE_LABELS["other"],
    )
    raw_date = str(record.get("date", "")).strip()
    try:
        parsed = datetime.strptime(raw_date, "%Y-%m-%d")
        date_text = f"{parsed.year}年{parsed.month}月{parsed.day}日"
    except ValueError:
        date_text = raw_date or "日期待确认"
    return f"{news_type} · {date_text}"


def news_html(record: dict[str, Any]) -> str:
    """把管理员确认的动态记录生成与原页面一致的新闻卡片。"""
    indent = " " * 16
    inner = indent + " " * 4
    record_id = html.escape(str(record.get("id", "")), quote=True)
    title = html.escape(str(record.get("title", "")))
    summary = html.escape(str(record.get("summary", "")))
    label = html.escape(news_date_label(record))
    attachment = str(record.get("attachment", "")).strip()
    original_filename = str(record.get("originalFilename", "附件")).strip()
    image = str(record.get("image", "")).strip()
    image_src = image or "images/news/news-placeholder.svg"
    image_alt = str(record.get("imageAlt", "")).strip() or (
        f"{str(record.get('title', '')).strip()}相关图片"
        if image
        else f"{str(record.get('title', '')).strip()}动态图片待更新"
    )

    lines = [
        (
            f'{indent}<article class="news-card" data-news-record '
            f'data-news-id="{record_id}">'
        ),
        (
            f'{inner}<img class="news-card-image" '
            f'src="{html.escape(image_src, quote=True)}" '
            f'alt="{html.escape(image_alt, quote=True)}" '
            'loading="lazy" decoding="async">'
        ),
        f'{inner}<span class="news-date">{label}</span>',
        f"{inner}<h3>{title}</h3>",
        f"{inner}<p>{summary}</p>",
    ]
    if attachment:
        lines.append(
            f'{inner}<a class="text-link" '
            f'href="{html.escape(attachment, quote=True)}" '
            'target="_blank" rel="noopener noreferrer">'
            f"查看附件：{html.escape(original_filename)}</a>"
        )
    link_href = str(record.get("linkHref", "")).strip()
    link_text = str(record.get("linkText", "")).strip()
    if link_href and link_text:
        lines.append(
            f'{inner}<a class="text-link" href="{html.escape(link_href, quote=True)}">'
            f"{html.escape(link_text)}</a>"
        )
    lines.append(f"{indent}</article>")
    return "\n".join(lines)


def render_news_page(source: str, records: list[dict[str, Any]]) -> str:
    """在给定页面源码中重建自动动态区域，并返回新源码。"""
    if NEWS_AUTO_START_MARKER not in source:
        raise ValueError("news.html 中缺少自动动态起始标记")
    if NEWS_AUTO_END_MARKER not in source:
        raise ValueError("news.html 中缺少自动动态结束标记")

    start_position = source.index(NEWS_AUTO_START_MARKER)
    end_position = source.index(NEWS_AUTO_END_MARKER, start_position)
    start_line = source.rfind("\n", 0, start_position) + 1
    end_line_break = source.find("\n", end_position)
    end_line = len(source) if end_line_break < 0 else end_line_break

    ordered = sorted(
        records,
        key=lambda record: (
            str(record.get("date", "")),
            str(record.get("addedAt", "")),
        ),
        reverse=True,
    )
    blocks = "\n\n".join(news_html(record) for record in ordered)
    marker_indent = " " * 16
    replacement_lines = [f"{marker_indent}{NEWS_AUTO_START_MARKER}"]
    if blocks:
        replacement_lines.extend(["", blocks, ""])
    replacement_lines.append(f"{marker_indent}{NEWS_AUTO_END_MARKER}")
    replacement = "\n".join(replacement_lines)
    updated = source[:start_line] + replacement + source[end_line:]

    return updated


def sync_news_to_page(records: list[dict[str, Any]]) -> None:
    """只重建 news.html 中预留的自动动态区域。"""
    if not NEWS_PAGE_FILE.exists():
        raise ValueError("找不到 news.html")
    source = NEWS_PAGE_FILE.read_text(encoding="utf-8")
    updated = render_news_page(source, records)
    temporary = NEWS_PAGE_FILE.with_suffix(".html.tmp")
    temporary.write_text(updated, encoding="utf-8")
    temporary.replace(NEWS_PAGE_FILE)


def normalize_metadata(value: Any) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def useful_metadata(value: str) -> bool:
    lowered = value.lower()
    rejected = {
        "untitled",
        "microsoft word",
        "wps office",
        "document",
        "anonymous",
    }
    return bool(value) and not any(item in lowered for item in rejected)


def clean_pdf_lines(text: str) -> list[str]:
    lines: list[str] = []
    for raw_line in text.splitlines():
        line = re.sub(r"\s+", " ", raw_line).strip()
        if not line:
            continue
        if re.fullmatch(r"\d{1,4}", line):
            continue
        lines.append(line)
    return lines


def title_from_lines(lines: list[str]) -> tuple[str, int]:
    skip_words = (
        "doi:",
        "http://",
        "https://",
        "abstract",
        "摘要",
        "关键词",
        "keywords",
        "received",
        "accepted",
        "copyright",
        "issn",
    )
    for index, line in enumerate(lines[:50]):
        lowered = line.lower()
        if any(word in lowered for word in skip_words):
            continue
        if not 8 <= len(line) <= 320:
            continue
        if len(re.findall(r"\d", line)) > len(line) * 0.45:
            continue
        return line, index
    return "", -1


def title_end_index(
    lines: list[str],
    title: str,
    fallback_index: int,
) -> int:
    """定位多行题目的末行，避免把题目续行误判成作者。"""
    compact_title = re.sub(r"[^0-9a-z\u3400-\u9fff]", "", title.lower())
    if not compact_title:
        return fallback_index

    for start in range(min(30, len(lines))):
        combined = ""
        for end in range(start, min(start + 6, len(lines))):
            combined += re.sub(
                r"[^0-9a-z\u3400-\u9fff]",
                "",
                lines[end].lower(),
            )
            if compact_title in combined:
                return end
            if (
                len(combined) >= max(12, int(len(compact_title) * 0.82))
                and combined in compact_title
            ):
                continue
            if len(combined) > len(compact_title) * 1.35:
                break
    return fallback_index


def author_names_from_lines(
    lines: list[str],
    title_index: int,
) -> list[str]:
    """逐行提取题目之后、单位或摘要之前的全部作者。"""
    if title_index < 0:
        return []

    stop_words = (
        "abstract",
        "摘要",
        "keyword",
        "关键词",
        "doi",
        "orcid",
        "corresponding author",
        "e-mail",
        "email",
        "department",
        "school of",
        "institute",
        "university",
        "大学",
        "学院",
        "研究院",
        "交通运输部",
        "key laboratory",
        "laboratory",
        "journal",
        "volume",
        "received",
        "accepted",
        "available online",
    )

    author_names: list[str] = []
    seen: set[str] = set()
    for line in lines[title_index + 1 : title_index + 30]:
        lowered = line.lower()

        # Elsevier 等 PDF 常把 a、b、c、星号和逗号单独拆成一行。
        if re.fullmatch(
            r"[\s,;:*†‡§#]*[a-z]?[\s,;:*†‡§#]*",
            line,
        ):
            continue

        if any(word in lowered for word in stop_words):
            if author_names:
                break
            continue
        if YEAR_PATTERN.search(line) or DOI_PATTERN.search(line):
            if author_names:
                break
            continue
        if not 2 <= len(line) <= 500:
            continue

        candidate = re.sub(r"^[\s,;:]+", "", line).strip()

        # 作者区通常由逗号、分号、and 或若干短姓名组成。
        has_separator = bool(
            re.search(
                r"[,;，；]|\s(?:and|&)\s",
                candidate,
                re.IGNORECASE,
            )
        )
        word_count = len(candidate.split())
        if not has_separator and word_count > 8:
            if author_names:
                break
            continue

        for name in parse_author_names(candidate):
            key = re.sub(r"[\W_]", "", name).lower()
            if key and key not in seen:
                seen.add(key)
                author_names.append(name)

    return author_names


def clean_author_name(name: str) -> str:
    name = normalize_metadata(name)
    name = re.sub(r"^[,;:\s]+|[,;:\s]+$", "", name)
    name = re.sub(r"^(?:dr|prof|professor)\.?\s+", "", name, flags=re.I)
    name = re.sub(r"\s*[\*†‡§#]+$", "", name)
    name = re.sub(r"\s*[¹²³⁴⁵⁶⁷⁸⁹⁰ᵃᵇᶜ]+$", "", name)
    name = re.sub(r"\s+(?:\d+(?:\s*,\s*\d+)*|[a-z])$", "", name)
    return name.strip()


def has_chinese_characters(value: str) -> bool:
    """判断文本是否包含汉字。"""
    return bool(re.search(r"[\u3400-\u9fff]", value or ""))


def is_chinese_paper(title: str) -> bool:
    """根据题名判断论文主要语言；允许题名中夹杂英文缩写。"""
    return len(re.findall(r"[\u3400-\u9fff]", title or "")) >= 4


def format_author_name(name: str) -> str:
    """把英文姓名统一为 Last, First；中文姓名保持原顺序。"""
    name = clean_author_name(name)
    if not name:
        return ""

    if re.search(r"[\u3400-\u9fff]", name) and not re.search(
        r"[A-Za-z]",
        name,
    ):
        return re.sub(r"[,，;；、\s]+", "", name).strip()

    if "," in name:
        last_name, given_name = name.split(",", 1)
        last_name = clean_author_name(last_name)
        given_name = clean_author_name(given_name)
        if last_name and given_name:
            return f"{last_name}, {given_name}"
        return last_name or given_name

    tokens = name.split()
    if len(tokens) == 1:
        return tokens[0]

    last_name = tokens[-1]
    given_name = " ".join(tokens[:-1])
    return f"{last_name}, {given_name}"


def parse_author_names(raw_authors: str) -> list[str]:
    """拆分作者并去重；中文姓名保持中文，英文姓名转为 Last, First。"""
    raw_authors = normalize_metadata(raw_authors)
    if not raw_authors:
        return []

    # 中文作者不能套用英文的“逗号两两配对”规则。
    if has_chinese_characters(raw_authors) and not re.search(
        r"[A-Za-z]",
        raw_authors,
    ):
        candidates = re.split(r"[,，;；、\s]+", raw_authors)
        formatted: list[str] = []
        seen: set[str] = set()
        for candidate in candidates:
            name = format_author_name(candidate)
            name = re.sub(r"[\d*†‡§#¹²³⁴⁵⁶⁷⁸⁹⁰ᵃᵇᶜ]+$", "", name)
            if not re.fullmatch(r"[\u3400-\u9fff·]{2,8}", name):
                continue
            if name not in seen:
                seen.add(name)
                formatted.append(name)
        return formatted

    raw_authors = raw_authors.replace("；", ";").replace("，", ",")
    raw_authors = re.sub(
        r"\s+(?:and|&)\s+",
        ";",
        raw_authors,
        flags=re.IGNORECASE,
    )
    raw_authors = re.sub(r"\bet\s+al\.?", "", raw_authors, flags=re.I)

    if ";" in raw_authors:
        candidates = raw_authors.split(";")
    else:
        comma_parts = [
            part.strip()
            for part in raw_authors.split(",")
            if part.strip()
        ]
        if (
            len(comma_parts) >= 2
            and len(comma_parts) % 2 == 0
            and all(len(part.split()) == 1 for part in comma_parts)
        ):
            candidates = [
                f"{comma_parts[index]}, {comma_parts[index + 1]}"
                for index in range(0, len(comma_parts), 2)
            ]
        elif len(comma_parts) > 1:
            candidates = comma_parts
        else:
            candidates = [raw_authors]

    formatted: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        name = format_author_name(candidate)
        if not name:
            continue
        key = re.sub(r"[\W_]", "", name).lower()
        if key and key not in seen:
            seen.add(key)
            formatted.append(name)
    return formatted


def authors_for_paper(
    names: list[str],
    title: str,
    limit: int | None = None,
) -> str:
    """按论文语言筛选并连接作者姓名。"""
    chinese = is_chinese_paper(title)
    matching = [
        name
        for name in names
        if has_chinese_characters(name) == chinese
    ]
    selected = matching or names
    if limit is not None:
        selected = selected[:limit]
    separator = "，" if chinese else "; "
    return separator.join(selected)


def select_author_names(
    title: str,
    *sources: list[str],
) -> list[str]:
    """从多个识别来源中选择人数最多且与题名语言一致的作者列表。"""
    chinese = is_chinese_paper(title)
    preferred = [
        [
            name
            for name in source
            if has_chinese_characters(name) == chinese
        ]
        for source in sources
    ]
    matching_sources = [source for source in preferred if source]
    candidates = matching_sources or [source for source in sources if source]
    return max(candidates, key=len, default=[])


def normalize_authors_for_paper(
    raw_authors: str,
    title: str,
    limit: int | None = None,
) -> str:
    """把任一入口的作者文本统一为与论文语言匹配的显示格式。"""
    return authors_for_paper(parse_author_names(raw_authors), title, limit)


def normalize_cnki_line(value: str) -> str:
    """统一知网 PDF 中的全角字符和异常空格。"""
    value = unicodedata.normalize("NFKC", value or "")
    value = value.replace("−", "-").replace("－", "-")
    return re.sub(r"\s+", " ", value).strip()


def cnki_chinese_authors(line: str) -> list[str]:
    """从知网首页中文作者行提取全部作者。"""
    compact = normalize_cnki_line(line)
    if re.search(
        r"引用格式|Citation|摘要|关键词|中图分类号|文章编号|"
        r"Vol\.?|No\.?|第\s*\d+\s*卷|\d{4}\s*年",
        compact,
        flags=re.IGNORECASE,
    ):
        return []
    parts = re.split(r"[,，]", compact)
    authors: list[str] = []
    for part in parts:
        name = re.sub(r"[\d*†‡\s]+", "", part)
        if re.fullmatch(r"[\u4e00-\u9fff·]{2,6}", name):
            authors.append(name)
    if len(authors) >= 2:
        return authors

    # 部分知网文字层不保留作者之间的逗号，只保留“姓名+单位序号”。
    numbered_names = re.findall(
        r"([\u4e00-\u9fff·](?:\s*[\u4e00-\u9fff·]){1,5})\s*\d+",
        compact,
    )
    authors = [re.sub(r"\s+", "", name) for name in numbered_names]
    return authors if len(authors) >= 2 else []


def cnki_english_authors(lines: list[str]) -> list[str]:
    """优先使用知网首页英文作者行生成“姓, 名”格式。"""
    for line in lines:
        normalized = normalize_cnki_line(line)
        candidates = re.split(r"[,，]", normalized)
        parsed: list[str] = []
        for candidate in candidates:
            match = re.fullmatch(
                r"\s*([A-Z]{2,})\s+([A-Za-z][A-Za-z-]*)\d*\s*",
                candidate,
            )
            if match:
                family, given = match.groups()
                parsed.append(f"{family.title()}, {given.title()}")
        if len(parsed) >= 2:
            return parsed
    return []


def pypdf_layout_texts(reader: PdfReader) -> list[str]:
    """使用 pypdf 的布局模式作为损坏知网交叉引用表的备用文字层。"""
    page_texts: list[str] = []
    for page in reader.pages:
        try:
            text = page.extract_text(extraction_mode="layout") or ""
        except (TypeError, ValueError):
            try:
                text = page.extract_text() or ""
            except Exception:
                text = ""
        except Exception:
            text = ""
        page_texts.append(text)
    return page_texts


def analyze_cnki_pdf(
    pdf_bytes: bytes,
    metadata: Any,
    filename: str,
    strict: bool = True,
    fallback_reader: PdfReader | None = None,
) -> dict[str, Any] | None:
    """按知网期刊首页版式提取题名、作者和完整书目信息。"""
    metadata_text = " ".join(
        normalize_metadata(metadata.get(key))
        for key in ("/Author", "/Creator", "/Producer")
    ).lower()
    looks_like_cnki_metadata = any(
        marker in metadata_text
        for marker in ("cnki", "readerex", "ttkn")
    )
    if pdfplumber is None:
        if looks_like_cnki_metadata:
            raise ValueError(
                "识别知网 PDF 需要 pdfplumber，请先安装后再上传"
            )
        return None

    page_texts: list[str] = []
    page_count = 0
    plumber_failed = False
    try:
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            page_count = len(pdf.pages)
            for page in pdf.pages:
                try:
                    page_texts.append(
                        page.extract_text(x_tolerance=2, y_tolerance=3) or ""
                    )
                except Exception:
                    plumber_failed = True
                    page_texts.append("")
    except Exception:
        plumber_failed = True

    # 某些知网网络首发 PDF 的交叉引用表不规范，pdfminer 会报
    # “No /Root object”，但 pypdf 仍能正确读取页面和文字层。
    if fallback_reader is not None and (
        plumber_failed
        or not page_texts
        or not page_texts[0].strip()
    ):
        fallback_texts = pypdf_layout_texts(fallback_reader)
        page_count = page_count or len(fallback_texts)
        if not page_texts:
            page_texts = fallback_texts
        else:
            page_texts = [
                text or (
                    fallback_texts[index]
                    if index < len(fallback_texts)
                    else ""
                )
                for index, text in enumerate(page_texts)
            ]

    if not page_texts or not any(text.strip() for text in page_texts):
        if looks_like_cnki_metadata:
            raise ValueError(
                "知网 PDF 未检测到可复制文字，可能是扫描版或文字层损坏；"
                "请先进行 OCR 后再上传"
            )
        return None

    first_text = page_texts[0] if page_texts else ""
    normalized_first = normalize_cnki_line(first_text)
    is_cnki = (
        looks_like_cnki_metadata
        or ".cnki." in normalized_first.lower()
        or (
            "中图分类号" in first_text
            and "文章编号" in first_text
        )
    )
    if not is_cnki:
        return None

    lines = [
        normalize_cnki_line(line)
        for line in first_text.splitlines()
        if normalize_cnki_line(line)
    ]
    normalized_page = normalize_cnki_line(first_text)
    abstract_index = next(
        (
            index
            for index, line in enumerate(lines)
            if re.match(r"^摘\s*要(?:\s*[:：]|\s+|$)", line)
        ),
        len(lines),
    )

    chinese_authors: list[str] = []
    author_index = -1
    for index, line in enumerate(lines[:abstract_index]):
        names = cnki_chinese_authors(line)
        if names:
            chinese_authors = names
            author_index = index
            break

    title = ""
    if author_index > 0:
        title_parts: list[str] = []
        for line in reversed(lines[max(0, author_index - 3):author_index]):
            compact = re.sub(r"\s+", "", line)
            if re.search(r"DOI|Vol\.?|第\d+卷|\d{4}年", compact, re.I):
                break
            if len(re.findall(r"[\u4e00-\u9fff]", compact)) >= 6:
                title_parts.insert(0, compact)
            elif title_parts:
                break
        title = "".join(title_parts)

    if not title:
        citation_title = re.search(
            r"引用格式[:：].{0,180}?(?:等|et\s+al)\s*[。.]\s*"
            r"(.*?)\s*\[J\]",
            normalized_page,
            flags=re.IGNORECASE,
        )
        if citation_title:
            title = re.sub(r"\s+", "", citation_title.group(1))

    english_authors = cnki_english_authors(lines[:abstract_index + 15])
    chinese_paper = is_chinese_paper(title)
    if chinese_paper:
        author_names = chinese_authors or english_authors
    else:
        author_names = english_authors or chinese_authors

    year = ""
    volume = ""
    issue = ""
    journal = ""
    for line in lines[:10]:
        compact = re.sub(r"\s+", "", line)
        volume_issue = re.search(r"第(\d+)卷第(\d+)期", compact)
        if volume_issue:
            volume, issue = volume_issue.groups()
        year_match = re.search(r"((?:19|20)\d{2})年", compact)
        if year_match:
            year = year_match.group(1)
        journal_match = re.search(
            r"期\s*(.*?)\s*Vol\.?\s*\d+",
            line,
            flags=re.IGNORECASE,
        )
        if not journal_match:
            journal_match = re.search(
                r"No\.?\s*\d+\s*(.*?)\s*第\s*\d+\s*卷",
                line,
                flags=re.IGNORECASE,
            )
        if journal_match:
            journal_candidate = re.sub(
                r"\s+",
                "",
                journal_match.group(1),
            ).strip(".,;:，。；：")
            if (
                not journal
                and len(
                    re.findall(
                        r"[A-Za-z\u4e00-\u9fff]",
                        journal_candidate,
                    )
                ) >= 2
            ):
                journal = journal_candidate

    # 部分知网页眉会把“年/卷/期”和具体数字拆到两条文字层。
    # 优先从首页底部的标准引文补全年、卷、期和页码。
    bibliography_match = re.search(
        r"((?:19|20)\d{2})\s*[,，]\s*(\d{1,4})\s*"
        r"\(\s*([\dxX]{1,4})\s*\)\s*[:：]\s*"
        r"(\d+\s*[-–—]\s*\d+)",
        normalized_page,
    )
    citation_pages = ""
    if bibliography_match:
        citation_year, citation_volume, citation_issue, citation_pages = (
            bibliography_match.groups()
        )
        year = year or citation_year
        volume = volume or citation_volume
        if not issue or issue == "0":
            issue = citation_issue
        citation_pages = re.sub(r"\s*[-–—]\s*", "-", citation_pages)

    citation_source = re.search(
        r"\[J\]\s*[.。]?\s*([^,，]{2,80})\s*[,，]\s*"
        r"((?:19|20)\d{2})\s*[,，]\s*(\d{1,4})\s*"
        r"\(\s*([\dxX]{1,4})\s*\)\s*[:：]\s*"
        r"(\d+\s*[-–—]\s*\d+)",
        normalized_page,
        flags=re.IGNORECASE,
    )
    if citation_source:
        (
            citation_journal,
            citation_year,
            citation_volume,
            citation_issue,
            source_pages,
        ) = citation_source.groups()
        citation_journal = re.sub(r"\s+", "", citation_journal).strip(
            ".,;:，。；："
        )
        if len(
            re.findall(r"[A-Za-z\u4e00-\u9fff]", citation_journal)
        ) >= 2:
            journal = journal or citation_journal
        year = year or citation_year
        volume = volume or citation_volume
        if not issue or issue == "0":
            issue = citation_issue
        citation_pages = citation_pages or re.sub(
            r"\s*[-–—]\s*",
            "-",
            source_pages,
        )

    if not year or not volume or not issue:
        for line in lines[:6]:
            header_numbers = re.search(
                r"((?:19|20)\d{2})\s+(\d{1,4})\s+(\d{1,4})\s*$",
                line,
            )
            if header_numbers:
                header_year, header_volume, header_issue = (
                    header_numbers.groups()
                )
                year = year or header_year
                volume = volume or header_volume
                issue = issue or header_issue
                break

    if not journal:
        for line in lines[:5]:
            compact = re.sub(r"\s+", "", line)
            chinese_count = len(re.findall(r"[\u4e00-\u9fff]", compact))
            if (
                2 <= chinese_count <= 20
                and not re.search(r"年第\d*卷第\d*期", compact)
                and not re.search(r"[:：]|文章编号|引用格式", compact)
                and not re.search(
                    r"^\(?\d+[.、]|(?:大学|学院).*\d{6}",
                    compact,
                )
                and not cnki_chinese_authors(line)
                and not (
                    title
                    and re.sub(r"\s+", "", title)[:8] in compact
                )
            ):
                journal = compact
                break

    doi_search_text = re.sub(
        r"\s*([./:_-])\s*",
        r"\1",
        normalize_cnki_line("\n".join(page_texts)),
    )
    doi_match = DOI_PATTERN.search(doi_search_text)
    doi = doi_match.group(0).rstrip(".,;:)]}") if doi_match else ""

    compact_all = re.sub(
        r"\s+",
        "",
        normalize_cnki_line("\n".join(page_texts)),
    )
    page_text = ""
    article_number = re.search(
        r"文章编号[:：]?[\dXx-]+\(((?:19|20)\d{2})\)"
        r"[\dXx]+-(\d+)-(\d+)",
        compact_all,
    )
    if article_number:
        article_year, start_text, count_text = article_number.groups()
        year = year or article_year
        start_page = int(start_text)
        article_page_count = int(count_text)
        end_page = start_page + article_page_count - 1
        page_text = f"{start_page}-{end_page}"
        continuation = re.search(r"下转第(\d+)页", compact_all)
        if continuation:
            continuation_page = int(continuation.group(1))
            if continuation_page > end_page:
                page_text += f", {continuation_page}"
    if not page_text:
        page_text = citation_pages

    citation_parts = [
        part
        for part in (
            f"{volume}({issue})" if volume and issue else volume,
            f"({year})" if year else "",
            page_text,
        )
        if part
    ]

    missing_fields = [
        label
        for label, value in (
            ("题名", title),
            ("作者", author_names),
            ("年份", year),
        )
        if not value
    ]
    if missing_fields and strict:
        raise ValueError(
            f"{filename}：知网 PDF 未可靠识别"
            + "、".join(missing_fields)
        )

    return {
        "type": "paper",
        "year": year,
        "title": title,
        "authors": authors_for_paper(author_names, title),
        "authorLine": authors_for_paper(author_names, title, 3),
        "journal": journal,
        "citation": " ".join(citation_parts),
        "doi": doi,
        "pages": len(page_texts),
        "originalFilename": filename,
        "textPreview": "\n".join(lines[:24]),
        "_detectedTitle": True,
        "_detectedAuthors": True,
        "_detectedYear": True,
        "_source": "cnki",
    }


def analyze_pdf(
    pdf_bytes: bytes,
    filename: str,
    strict: bool = True,
) -> dict[str, Any]:
    if not pdf_bytes.startswith(b"%PDF"):
        raise ValueError("所选文件不是有效的 PDF")

    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
    except Exception as exc:
        raise ValueError("PDF 无法解析，文件可能损坏或已加密") from exc

    if reader.is_encrypted:
        try:
            reader.decrypt("")
        except Exception as exc:
            raise ValueError("暂不支持有密码的 PDF") from exc

    metadata = reader.metadata or {}
    cnki_result = analyze_cnki_pdf(
        pdf_bytes,
        metadata,
        filename,
        strict=strict,
        fallback_reader=reader,
    )
    if cnki_result:
        return cnki_result

    page_text: list[str] = []
    for page in reader.pages[: min(3, len(reader.pages))]:
        try:
            page_text.append(page.extract_text() or "")
        except Exception:
            page_text.append("")

    text = "\n".join(page_text)
    lines = clean_pdf_lines(text)

    metadata_title = normalize_metadata(metadata.get("/Title"))
    metadata_author = normalize_metadata(metadata.get("/Author"))
    metadata_subject = normalize_metadata(metadata.get("/Subject"))

    detected_title, detected_title_index = title_from_lines(lines)
    title = (
        metadata_title
        if useful_metadata(metadata_title)
        else detected_title
    )
    if not title:
        title = Path(filename).stem

    title_index = title_end_index(
        lines,
        title,
        detected_title_index,
    )
    body_authors = author_names_from_lines(lines, title_index)
    metadata_authors = (
        parse_author_names(metadata_author)
        if useful_metadata(metadata_author)
        else []
    )

    author_names = select_author_names(title, body_authors, metadata_authors)
    authors = authors_for_paper(author_names, title)
    main_authors = authors_for_paper(author_names, title, 3)

    journal = (
        metadata_subject
        if useful_metadata(metadata_subject)
        else ""
    )

    doi_match = DOI_PATTERN.search(text)
    doi = ""
    if doi_match:
        doi = doi_match.group(0).rstrip(".,;:)]}")

    current_year = datetime.now().year
    years = [
        int(year)
        for year in YEAR_PATTERN.findall(text)
        if 1900 <= int(year) <= current_year + 2
    ]
    year = str(years[0] if years else current_year)

    preview = "\n".join(lines[:24])
    return {
        "type": "paper",
        "year": year,
        "title": title,
        "authors": authors,
        "authorLine": main_authors,
        "journal": journal,
        "citation": "",
        "doi": doi,
        "pages": len(reader.pages),
        "originalFilename": filename,
        "textPreview": preview,
        "_detectedTitle": bool(
            useful_metadata(metadata_title) or detected_title
        ),
        "_detectedAuthors": bool(author_names),
        "_detectedYear": bool(years),
    }


def decode_text_attachment(file_bytes: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-16", "gb18030"):
        try:
            return file_bytes.decode(encoding)
        except UnicodeDecodeError:
            continue
    return file_bytes.decode("utf-8", errors="replace")


def extract_docx_text(file_bytes: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(file_bytes)) as archive:
            document_info = archive.getinfo("word/document.xml")
            if document_info.file_size > 12 * 1024 * 1024:
                raise ValueError("DOCX 正文过大，无法安全解析")
            document_xml = archive.read("word/document.xml")
    except ValueError:
        raise
    except (KeyError, OSError, zipfile.BadZipFile) as exc:
        raise ValueError("DOCX 无法解析，文件可能损坏") from exc

    try:
        root = ElementTree.fromstring(document_xml)
    except ElementTree.ParseError as exc:
        raise ValueError("DOCX 正文结构无法识别") from exc

    paragraphs: list[str] = []
    for paragraph in root.iter():
        if not paragraph.tag.endswith("}p"):
            continue
        text_parts = [
            node.text or ""
            for node in paragraph.iter()
            if node.tag.endswith("}t")
        ]
        paragraph_text = normalize_metadata("".join(text_parts))
        if paragraph_text:
            paragraphs.append(paragraph_text)
    return "\n".join(paragraphs)


def news_category_from_text(text: str) -> str:
    lowered = text.lower()
    category_keywords = (
        ("meeting", ("组会", "周会", "meeting")),
        ("conference", ("会议", "论坛", "conference", "symposium")),
        ("lecture", ("报告", "讲座", "lecture", "seminar")),
        ("project", ("项目", "试验", "实验", "调研", "进展")),
        ("team", ("团队", "团建", "活动", "获奖")),
    )
    for category, keywords in category_keywords:
        if any(keyword in lowered for keyword in keywords):
            return category
    return "other"


def news_date_from_text(text: str) -> tuple[str, bool]:
    patterns = (
        re.compile(
            r"(?P<year>20\d{2})\s*年\s*(?P<month>\d{1,2})\s*月\s*"
            r"(?P<day>\d{1,2})\s*日"
        ),
        re.compile(
            r"(?<!\d)(?P<year>20\d{2})[-/.](?P<month>\d{1,2})"
            r"[-/.](?P<day>\d{1,2})(?!\d)"
        ),
    )
    for pattern in patterns:
        match = pattern.search(text)
        if not match:
            continue
        try:
            parsed = datetime(
                int(match.group("year")),
                int(match.group("month")),
                int(match.group("day")),
            )
        except ValueError:
            continue
        return parsed.strftime("%Y-%m-%d"), True
    return datetime.now().strftime("%Y-%m-%d"), False


def news_title_and_summary(
    text: str,
    filename: str,
    preferred_title: str = "",
) -> tuple[str, str, list[str]]:
    lines = clean_pdf_lines(text)
    title = normalize_metadata(preferred_title)
    if not title:
        for line in lines[:20]:
            if 4 <= len(line) <= 180 and not re.fullmatch(
                r"(?:20\d{2})[-/.年]\d{1,2}.*",
                line,
            ):
                title = line.lstrip("# ")
                break
    if not title:
        title = Path(filename).stem

    body_lines: list[str] = []
    normalized_title = re.sub(r"\s+", "", title).lower()
    for line in lines:
        normalized_line = re.sub(r"\s+", "", line).lower()
        if not normalized_line or normalized_line == normalized_title:
            continue
        if len(line) < 8:
            continue
        body_lines.append(line)

    summary = ""
    if body_lines:
        summary = body_lines[0]
        for line in body_lines[1:4]:
            if len(summary) >= 180:
                break
            summary = f"{summary} {line}"
        if len(summary) > 260:
            summary = summary[:257].rstrip() + "…"
    return title, summary, lines


def analyze_news_attachment(
    file_bytes: bytes,
    filename: str,
) -> dict[str, Any]:
    if not file_bytes:
        raise ValueError("附件内容为空")

    safe_name = Path(filename).name
    suffix = Path(safe_name).suffix.lower()
    if suffix not in NEWS_ALLOWED_SUFFIXES:
        raise ValueError("学术动态附件仅支持 PDF、DOCX、TXT、MD、JPG、PNG 或 WEBP")

    preferred_title = ""
    text = ""
    pages: int | None = None
    recognition_note = "已提取附件中的可识别文字，请人工核对。"

    if suffix == ".pdf":
        result = analyze_pdf(file_bytes, safe_name, strict=False)
        preferred_title = str(result.get("title", ""))
        text = str(result.get("textPreview", ""))
        pages = int(result.get("pages", 0))
        if not text.strip():
            recognition_note = "该 PDF 未提取到文字，可能是扫描件，请人工填写。"
    elif suffix == ".docx":
        text = extract_docx_text(file_bytes)
        if not text.strip():
            recognition_note = "该 DOCX 未提取到正文，请人工填写。"
    elif suffix in {".txt", ".md"}:
        text = decode_text_attachment(file_bytes)
    else:
        valid_image = (
            suffix in {".jpg", ".jpeg"}
            and file_bytes.startswith(b"\xff\xd8\xff")
        ) or (
            suffix == ".png"
            and file_bytes.startswith(b"\x89PNG\r\n\x1a\n")
        ) or (
            suffix == ".webp"
            and file_bytes.startswith(b"RIFF")
            and file_bytes[8:12] == b"WEBP"
        )
        if not valid_image:
            raise ValueError("图片附件格式与扩展名不一致或文件已损坏")
        recognition_note = "图片将作为动态配图保存，当前不进行图片文字 OCR，请人工填写。"

    title, summary, lines = news_title_and_summary(
        text,
        safe_name,
        preferred_title,
    )
    date, detected_date = news_date_from_text(text or safe_name)
    combined_text = "\n".join([title, text, safe_name])
    mime_type = mimetypes.guess_type(safe_name)[0] or "application/octet-stream"
    return {
        "category": news_category_from_text(combined_text),
        "date": date,
        "title": title,
        "summary": summary,
        "originalFilename": safe_name,
        "mimeType": mime_type,
        "pages": pages,
        "textPreview": "\n".join(lines[:30]),
        "recognitionNote": recognition_note,
        "detectedDate": detected_date,
        "isImage": suffix in NEWS_IMAGE_SUFFIXES,
    }


def clean_crossref_text(value: Any) -> str:
    """把 Crossref 字段整理成可直接显示的纯文本。"""
    if isinstance(value, list):
        value = value[0] if value else ""
    text = html.unescape(str(value or ""))
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def crossref_metadata(doi: str) -> dict[str, str]:
    """按 DOI 获取出版商提交到 Crossref 的标准书目信息。"""
    if not doi:
        return {}

    request = Request(
        f"https://api.crossref.org/works/{quote(doi, safe='')}",
        headers={
            "Accept": "application/json",
            "User-Agent": "CHD-research-site-achievement-uploader/1.0",
        },
    )
    try:
        with urlopen(request, timeout=20) as response:
            payload = json.load(response)
    except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as exc:
        print(f"Crossref 元数据读取失败，将使用 PDF 识别结果：{exc}")
        return {}

    message = payload.get("message", {})
    if not isinstance(message, dict):
        return {}

    author_names: list[str] = []
    for author in message.get("author", []):
        if not isinstance(author, dict):
            continue
        family = clean_crossref_text(author.get("family"))
        given = clean_crossref_text(author.get("given"))
        name = clean_crossref_text(author.get("name"))
        formatted = (
            f"{family}, {given}" if family and given else family or given or name
        )
        if formatted:
            author_names.append(formatted)

    year = ""
    for date_key in ("published-print", "published-online", "issued"):
        date_parts = message.get(date_key, {}).get("date-parts", [])
        if date_parts and date_parts[0]:
            candidate = str(date_parts[0][0])
            if re.fullmatch(r"(?:19|20)\d{2}", candidate):
                year = candidate
                break

    volume = clean_crossref_text(message.get("volume"))
    issue = clean_crossref_text(message.get("issue"))
    page = clean_crossref_text(
        message.get("page") or message.get("article-number")
    )
    volume_issue = volume
    if issue:
        volume_issue = f"{volume}({issue})" if volume else f"({issue})"
    citation_parts = [part for part in (volume_issue, f"({year})" if year else "", page) if part]

    return {
        "title": clean_crossref_text(message.get("title")),
        "authors": "; ".join(author_names),
        "authorLine": "; ".join(author_names[:3]),
        "journal": clean_crossref_text(message.get("container-title")),
        "citation": " ".join(citation_parts),
        "year": year,
        "doi": clean_crossref_text(message.get("DOI")) or doi,
    }


def load_sidecar(pdf_path: Path) -> dict[str, str]:
    """读取与 PDF 同名的可选 JSON 覆盖文件。"""
    sidecar_path = pdf_path.with_suffix(".json")
    if not sidecar_path.exists():
        return {}
    try:
        payload = json.loads(sidecar_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"{sidecar_path.name} 无法读取或 JSON 格式错误") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"{sidecar_path.name} 顶层必须是 JSON 对象")
    allowed = {*REVIEW_FIELDS, "authorLine"}
    return {
        key: str(value).strip()
        for key, value in payload.items()
        if key in allowed and value is not None
    }


def existing_pdf_hashes(records: list[dict[str, Any]]) -> set[str]:
    """计算已发布附件哈希，防止重复上传同一篇 PDF。"""
    hashes = {
        str(record.get("sourceSha256", "")).lower()
        for record in records
        if record.get("sourceSha256")
    }
    for record in records:
        pdf_relative = str(record.get("pdf", "")).strip()
        if not pdf_relative:
            continue
        pdf_path = ROOT / Path(pdf_relative)
        if pdf_path.is_file():
            hashes.add(hashlib.sha256(pdf_path.read_bytes()).hexdigest())
    return hashes


def write_action_summary(
    lines: list[str],
    heading: str = "成果 PDF 自动处理",
) -> None:
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_path:
        return
    with open(summary_path, "a", encoding="utf-8") as summary:
        summary.write(f"## {heading}\n\n")
        summary.write("\n".join(f"- {line}" for line in lines) + "\n")


def incoming_pdf_paths() -> list[Path]:
    """返回 GitHub 待审核目录中的全部 PDF。"""
    INCOMING_ROOT.mkdir(parents=True, exist_ok=True)
    return sorted(
        path
        for path in INCOMING_ROOT.rglob("*")
        if path.is_file() and path.suffix.lower() == ".pdf"
    )


def detect_review_fields(pdf_path: Path) -> dict[str, str]:
    """尽量识别 PDF，并生成供人工修改的字段。"""
    detected = analyze_pdf(
        pdf_path.read_bytes(),
        pdf_path.name,
        strict=False,
    )
    crossref = (
        {}
        if detected.get("_source") == "cnki"
        else crossref_metadata(str(detected.get("doi", "")))
    )
    if is_chinese_paper(str(detected.get("title", ""))):
        for language_field in ("title", "authors", "authorLine"):
            crossref.pop(language_field, None)

    merged = {
        key: str(value).strip()
        for key, value in detected.items()
        if not key.startswith("_") and isinstance(value, (str, int))
    }
    merged.update(
        {
            key: str(value).strip()
            for key, value in crossref.items()
            if value
        }
    )
    title = merged.get("title", "")
    authors = normalize_authors_for_paper(
        merged.get("authors", ""),
        title,
    )
    return {
        "type": merged.get("type", "paper") or "paper",
        "year": merged.get("year", ""),
        "title": title,
        "authors": authors,
        "journal": merged.get("journal", ""),
        "citation": merged.get("citation", ""),
        "doi": merged.get("doi", ""),
    }


def save_review_draft(
    pdf_path: Path,
    fields: dict[str, str],
    warning: str = "",
) -> Path:
    """在 PDF 旁生成可通过 GitHub 网页编辑的审核 JSON。"""
    review_path = pdf_path.with_suffix(".json")
    payload: dict[str, str] = {
        "_instructions": (
            "请检查并修改下面字段，保存后到 Actions 运行"
            "“发布已人工确认的成果”"
        ),
        "_pdf": pdf_path.name,
    }
    if warning:
        payload["_warning"] = warning
    payload.update({field: fields.get(field, "") for field in REVIEW_FIELDS})
    temporary = review_path.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(review_path)
    return review_path


def prepare_incoming_reviews() -> int:
    """只生成审核 JSON，不发布 PDF。"""
    ensure_storage()
    pdf_paths = incoming_pdf_paths()
    records = load_achievements()
    if not pdf_paths:
        print("incoming-achievements 中没有待处理 PDF。")
        write_action_summary(
            ["没有发现待识别 PDF。"],
            "成果 PDF 识别草稿",
        )
        return 0

    known_hashes = existing_pdf_hashes(records)
    messages: list[str] = []
    created = 0

    for pdf_path in pdf_paths:
        review_path = pdf_path.with_suffix(".json")
        if review_path.exists():
            messages.append(f"等待人工确认：{review_path.name}")
            continue
        digest = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
        warnings: list[str] = []
        if digest in known_hashes:
            warnings.append("该 PDF 与已发布附件重复，请不要再次发布")
        fields = detect_review_fields(pdf_path)
        missing_labels = [
            label
            for field, label in (
                ("year", "年份 year"),
                ("title", "题名 title"),
                ("authors", "作者 authors"),
            )
            if not fields.get(field)
        ]
        if missing_labels:
            warnings.append("请人工填写：" + "、".join(missing_labels))
        save_review_draft(pdf_path, fields, "；".join(warnings))
        created += 1
        messages.append(f"已生成审核文件：{review_path.name}")

    write_action_summary(messages, "成果 PDF 识别草稿")
    for message in messages:
        print(message)
    return created


def select_reviewed_pdfs(filename: str = "") -> list[Path]:
    """按工作流输入选择一个 PDF；留空时选择全部待审核 PDF。"""
    pdf_paths = incoming_pdf_paths()
    target = filename.strip().replace("\\", "/")
    if not target:
        return pdf_paths
    matches = [
        path
        for path in pdf_paths
        if path.name == target
        or path.stem == Path(target).stem
        or path.relative_to(INCOMING_ROOT).as_posix() == target
    ]
    if not matches:
        raise ValueError(f"找不到待发布 PDF：{filename}")
    if len(matches) > 1:
        raise ValueError(f"PDF 名称不唯一，请填写相对路径：{filename}")
    return matches


def publish_reviewed_achievements(filename: str = "") -> int:
    """使用人工修改后的同名 JSON 发布成果。"""
    ensure_storage()
    pdf_paths = select_reviewed_pdfs(filename)
    records = load_achievements()
    if not pdf_paths:
        sync_achievements_to_publications(records)
        print("没有待发布 PDF。")
        write_action_summary(
            ["没有待发布 PDF。"],
            "发布已人工确认的成果",
        )
        return 0

    known_hashes = existing_pdf_hashes(records)
    pending: list[tuple[Path, Path, Path, dict[str, Any]]] = []
    for pdf_path in pdf_paths:
        review_path = pdf_path.with_suffix(".json")
        if not review_path.exists():
            raise ValueError(
                f"{pdf_path.name}：尚未生成审核 JSON，请等待识别工作流完成"
            )
        reviewed = load_sidecar(pdf_path)
        digest = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
        if digest in known_hashes:
            raise ValueError(f"{pdf_path.name}：该 PDF 已经发布，不能重复添加")

        achievement_type = reviewed.get("type", "paper")
        year = reviewed.get("year", "")
        title = reviewed.get("title", "")
        authors = normalize_authors_for_paper(
            reviewed.get("authors", ""),
            title,
        )
        if achievement_type not in VALID_TYPES:
            raise ValueError(f"{pdf_path.name}：成果类型不正确")
        if not re.fullmatch(r"(?:19|20)\d{2}", year):
            raise ValueError(f"{review_path.name}：请填写四位成果年份")
        if not title:
            raise ValueError(f"{review_path.name}：请填写成果题目")
        if achievement_type == "paper" and not authors:
            raise ValueError(f"{review_path.name}：请填写论文作者")

        author_line = normalize_authors_for_paper(authors, title, 3)
        record_id = f"{year}-{digest[:12]}"
        year_folder = PDF_ROOT / year
        stored_filename = f"{record_id}.pdf"
        destination = year_folder / stored_filename
        if destination.exists():
            raise ValueError(f"目标附件已存在：{destination.name}")

        doi = re.sub(
            r"^https?://(?:dx\.)?doi\.org/",
            "",
            reviewed.get("doi", ""),
            flags=re.IGNORECASE,
        )
        record = {
            "id": record_id,
            "type": achievement_type,
            "year": year,
            "title": title,
            "authorLine": author_line,
            "authors": authors,
            "journal": reviewed.get("journal", ""),
            "citation": reviewed.get("citation", ""),
            "doi": doi,
            "pdf": f"files/achievements/{year}/{stored_filename}",
            "originalFilename": pdf_path.name,
            "addedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
            "sourceSha256": digest,
        }
        pending.append((pdf_path, review_path, destination, record))
        known_hashes.add(digest)

    moved: list[tuple[Path, Path]] = []
    original_records = list(records)
    try:
        for pdf_path, _review_path, destination, record in pending:
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(pdf_path), str(destination))
            moved.append((pdf_path, destination))
            records.append(record)
        save_achievements(records)
        sync_achievements_to_publications(records)
        for _pdf_path, review_path, _destination, _record in pending:
            review_path.unlink()
    except Exception:
        save_achievements(original_records)
        sync_achievements_to_publications(original_records)
        for original, destination in reversed(moved):
            if destination.exists():
                original.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(destination), str(original))
        raise

    messages = [f"已发布：{item[3]['title']}" for item in pending]
    write_action_summary(messages, "发布已人工确认的成果")
    for message in messages:
        print(message)
    return len(pending)


def incoming_news_paths() -> list[Path]:
    """返回 GitHub 待审核目录中的全部学术动态附件。"""
    INCOMING_NEWS_ROOT.mkdir(parents=True, exist_ok=True)
    return sorted(
        path
        for path in INCOMING_NEWS_ROOT.rglob("*")
        if path.is_file() and path.suffix.lower() in NEWS_ALLOWED_SUFFIXES
    )


def load_news_sidecar(attachment_path: Path) -> dict[str, str]:
    """读取学术动态附件旁经过人工确认的 JSON。"""
    sidecar_path = attachment_path.with_suffix(".json")
    if not sidecar_path.exists():
        return {}
    try:
        payload = json.loads(sidecar_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"{sidecar_path.name} 无法读取或 JSON 格式错误") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"{sidecar_path.name} 顶层必须是 JSON 对象")
    return {
        key: str(value).strip()
        for key, value in payload.items()
        if key in NEWS_REVIEW_FIELDS and value is not None
    }


def existing_news_hashes(records: list[dict[str, Any]]) -> set[str]:
    """计算已发布动态附件哈希，防止重复发布。"""
    hashes = {
        str(record.get("sourceSha256", "")).lower()
        for record in records
        if record.get("sourceSha256")
    }
    for record in records:
        attachment = str(record.get("attachment", "")).strip()
        if not attachment:
            continue
        attachment_path = ROOT / Path(attachment)
        if attachment_path.is_file():
            hashes.add(hashlib.sha256(attachment_path.read_bytes()).hexdigest())
    return hashes


def detect_news_review_fields(attachment_path: Path) -> dict[str, str]:
    """识别学术动态附件并整理成待人工检查的字段。"""
    detected = analyze_news_attachment(
        attachment_path.read_bytes(),
        attachment_path.name,
    )
    return {
        field: str(detected.get(field, "")).strip()
        for field in NEWS_REVIEW_FIELDS
    }


def save_news_review_draft(
    attachment_path: Path,
    fields: dict[str, str],
    warning: str = "",
) -> Path:
    """在动态附件旁生成可通过 GitHub 网页编辑的审核 JSON。"""
    review_path = attachment_path.with_suffix(".json")
    payload: dict[str, str] = {
        "_instructions": (
            "请检查并修改下面字段，保存后到 Actions 运行"
            "“发布已人工确认的学术动态”"
        ),
        "_attachment": attachment_path.name,
    }
    if warning:
        payload["_warning"] = warning
    payload.update({field: fields.get(field, "") for field in NEWS_REVIEW_FIELDS})
    temporary = review_path.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(review_path)
    return review_path


def prepare_incoming_news_reviews() -> int:
    """识别动态附件并生成审核 JSON，不直接发布。"""
    ensure_storage()
    attachment_paths = incoming_news_paths()
    records = load_news()
    if not attachment_paths:
        print("incoming-news 中没有待处理附件。")
        write_action_summary(
            ["没有发现待识别附件。"],
            "学术动态附件识别草稿",
        )
        return 0

    known_hashes = existing_news_hashes(records)
    messages: list[str] = []
    created = 0
    for attachment_path in attachment_paths:
        review_path = attachment_path.with_suffix(".json")
        if review_path.exists():
            messages.append(f"等待人工确认：{review_path.name}")
            continue

        file_bytes = attachment_path.read_bytes()
        digest = hashlib.sha256(file_bytes).hexdigest()
        detected = analyze_news_attachment(file_bytes, attachment_path.name)
        fields = {
            field: str(detected.get(field, "")).strip()
            for field in NEWS_REVIEW_FIELDS
        }
        warnings: list[str] = []
        if digest in known_hashes:
            warnings.append("该附件与已发布动态重复，请不要再次发布")
        if not detected.get("detectedDate"):
            warnings.append("日期未从附件中可靠识别，请人工核对")
        missing_labels = [
            label
            for field, label in (
                ("date", "日期 date"),
                ("title", "标题 title"),
                ("summary", "摘要 summary"),
            )
            if not fields.get(field)
        ]
        if missing_labels:
            warnings.append("请人工填写：" + "、".join(missing_labels))
        save_news_review_draft(
            attachment_path,
            fields,
            "；".join(warnings),
        )
        created += 1
        messages.append(f"已生成审核文件：{review_path.name}")

    write_action_summary(messages, "学术动态附件识别草稿")
    for message in messages:
        print(message)
    return created


def select_reviewed_news(filename: str = "") -> list[Path]:
    """按工作流输入选择一个动态附件；留空时选择全部。"""
    attachment_paths = incoming_news_paths()
    target = filename.strip().replace("\\", "/")
    if not target:
        return attachment_paths
    matches = [
        path
        for path in attachment_paths
        if path.name == target
        or path.stem == Path(target).stem
        or path.relative_to(INCOMING_NEWS_ROOT).as_posix() == target
    ]
    if not matches:
        raise ValueError(f"找不到待发布的学术动态附件：{filename}")
    if len(matches) > 1:
        raise ValueError(f"附件名称不唯一，请填写相对路径：{filename}")
    return matches


def publish_reviewed_news(filename: str = "") -> int:
    """使用人工修改后的同名 JSON 发布学术动态。"""
    ensure_storage()
    attachment_paths = select_reviewed_news(filename)
    records = load_news()
    if not attachment_paths:
        sync_news_to_page(records)
        print("没有待发布的学术动态附件。")
        write_action_summary(
            ["没有待发布附件。"],
            "发布已人工确认的学术动态",
        )
        return 0

    known_hashes = existing_news_hashes(records)
    pending: list[tuple[Path, Path, Path, dict[str, Any]]] = []
    for attachment_path in attachment_paths:
        review_path = attachment_path.with_suffix(".json")
        if not review_path.exists():
            raise ValueError(
                f"{attachment_path.name}：尚未生成审核 JSON，请等待识别工作流完成"
            )

        reviewed = load_news_sidecar(attachment_path)
        file_bytes = attachment_path.read_bytes()
        analyzed = analyze_news_attachment(file_bytes, attachment_path.name)
        digest = hashlib.sha256(file_bytes).hexdigest()
        if digest in known_hashes:
            raise ValueError(f"{attachment_path.name}：该附件已经发布，不能重复添加")

        category = reviewed.get("category", "")
        raw_date = reviewed.get("date", "")
        title = reviewed.get("title", "")
        summary = reviewed.get("summary", "")
        if category not in VALID_NEWS_TYPES:
            raise ValueError(f"{review_path.name}：动态分类不正确")
        try:
            parsed_date = datetime.strptime(raw_date, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError(
                f"{review_path.name}：日期必须采用 YYYY-MM-DD 格式"
            ) from exc
        if not (1900 <= parsed_date.year <= 2100):
            raise ValueError(f"{review_path.name}：动态年份超出允许范围")
        if not title:
            raise ValueError(f"{review_path.name}：请填写动态标题")
        if not summary:
            raise ValueError(f"{review_path.name}：请填写动态摘要")

        suffix = attachment_path.suffix.lower()
        record_id = f"{parsed_date.strftime('%Y%m%d')}-{digest[:12]}"
        year_folder = NEWS_FILE_ROOT / str(parsed_date.year)
        destination = year_folder / f"{record_id}{suffix}"
        if destination.exists():
            raise ValueError(f"目标附件已存在：{destination.name}")
        relative_attachment = destination.relative_to(ROOT).as_posix()
        record = {
            "id": record_id,
            "category": category,
            "date": raw_date,
            "title": title,
            "summary": summary,
            "attachment": relative_attachment,
            "image": (
                relative_attachment if suffix in NEWS_IMAGE_SUFFIXES else ""
            ),
            "originalFilename": attachment_path.name,
            "mimeType": str(analyzed.get("mimeType", "")),
            "addedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
            "sourceSha256": digest,
        }
        pending.append((attachment_path, review_path, destination, record))
        known_hashes.add(digest)

    moved: list[tuple[Path, Path]] = []
    original_records = list(records)
    try:
        for attachment_path, _review_path, destination, record in pending:
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(attachment_path), str(destination))
            moved.append((attachment_path, destination))
            records.append(record)
        save_news(records)
        sync_news_to_page(records)
        for _attachment_path, review_path, _destination, _record in pending:
            review_path.unlink()
    except Exception:
        save_news(original_records)
        sync_news_to_page(original_records)
        for original, destination in reversed(moved):
            if destination.exists():
                original.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(destination), str(original))
        raise

    messages = [f"已发布：{item[3]['title']}" for item in pending]
    write_action_summary(messages, "发布已人工确认的学术动态")
    for message in messages:
        print(message)
    return len(pending)


def process_incoming_achievements() -> int:
    """兼容旧命令：现在只生成审核 JSON，不再直接发布。"""
    return prepare_incoming_reviews()


def parse_multipart(
    handler: SimpleHTTPRequestHandler,
) -> tuple[dict[str, str], dict[str, tuple[str, bytes]]]:
    content_type = handler.headers.get("Content-Type", "")
    if "multipart/form-data" not in content_type:
        raise ValueError("请求格式必须是 multipart/form-data")

    try:
        length = int(handler.headers.get("Content-Length", "0"))
    except ValueError as exc:
        raise ValueError("无效的上传大小") from exc
    if length <= 0 or length > MAX_UPLOAD_BYTES:
        raise ValueError("附件大小必须在 80MB 以内")

    body = handler.rfile.read(length)
    envelope = (
        f"Content-Type: {content_type}\r\n"
        "MIME-Version: 1.0\r\n\r\n"
    ).encode("utf-8") + body
    message = BytesParser(policy=policy.default).parsebytes(envelope)

    fields: dict[str, str] = {}
    files: dict[str, tuple[str, bytes]] = {}
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if not name:
            continue
        payload = part.get_payload(decode=True) or b""
        filename = part.get_filename()
        if filename:
            files[name] = (Path(filename).name, payload)
        else:
            charset = part.get_content_charset() or "utf-8"
            fields[name] = payload.decode(charset, errors="replace").strip()
    return fields, files


def open_manager_page(url: str) -> None:
    """使用系统默认浏览器打开管理器，兼容直接从 PyCharm 运行。"""
    try:
        if os.name == "nt":
            os.startfile(url)  # type: ignore[attr-defined]
            return
        if webbrowser.open_new_tab(url):
            return
    except OSError as exc:
        print(f"浏览器未能自动打开：{exc}")

    print(f"请手动在浏览器中打开：{url}")


def validated_member_fields(fields: dict[str, str]) -> dict[str, Any]:
    category = fields.get("category", "").strip()
    if category not in VALID_MEMBER_CATEGORIES:
        raise ValueError("成员分类不正确")
    name = normalize_metadata(fields.get("name", ""))
    role = normalize_metadata(fields.get("role", ""))
    affiliation = normalize_metadata(fields.get("affiliation", ""))
    title = normalize_metadata(fields.get("title", ""))
    summary = normalize_metadata(fields.get("summary", ""))
    year = fields.get("year", "").strip()
    if category in {"student", "alumni"} and not re.fullmatch(r"(?:19|20)\d{2}", year):
        raise ValueError("在校学生或毕业成员必须填写四位年份")
    if year and not re.fullmatch(r"(?:19|20)\d{2}", year):
        raise ValueError("年份必须是 1900 至 2099 之间的四位数字")
    if not name:
        raise ValueError("成员姓名不能为空")
    if not summary:
        raise ValueError("成员简介不能为空")
    if len(name) > 80:
        raise ValueError("成员姓名不能超过 80 个字符")
    if len(role) > 120 or len(title) > 160 or len(affiliation) > 180:
        raise ValueError("成员身份、所在单位或研究方向过长")
    if len(summary) > 1200:
        raise ValueError("成员简介不能超过 1200 个字符")
    tags = [
        normalize_metadata(item)
        for item in re.split(r"[，,、;；\n]+", fields.get("tags", ""))
        if normalize_metadata(item)
    ][:8]
    try:
        order = int(fields.get("order", "9999") or "9999")
    except ValueError as exc:
        raise ValueError("排序值必须是整数") from exc
    return {
        "category": category,
        "year": year,
        "name": name,
        "role": role,
        "affiliation": affiliation,
        "title": title,
        "summary": summary,
        "tags": tags,
        "order": max(0, min(order, 9999)),
        "example": fields.get("example", "").lower() in {"1", "true", "yes", "on"},
    }


def validate_member_photo(filename: str, file_bytes: bytes) -> tuple[str, str]:
    safe_filename = Path(filename).name
    suffix = Path(safe_filename).suffix.lower()
    if suffix not in MEMBER_IMAGE_SUFFIXES:
        raise ValueError("成员照片仅支持 JPG、PNG 或 WEBP")
    if not file_bytes or len(file_bytes) > 12 * 1024 * 1024:
        raise ValueError("成员照片大小必须在 12MB 以内")
    signatures = {
        ".jpg": file_bytes.startswith(b"\xff\xd8\xff"),
        ".jpeg": file_bytes.startswith(b"\xff\xd8\xff"),
        ".png": file_bytes.startswith(b"\x89PNG\r\n\x1a\n"),
        ".webp": file_bytes.startswith(b"RIFF") and file_bytes[8:12] == b"WEBP",
    }
    if not signatures.get(suffix, False):
        raise ValueError("成员照片内容与文件扩展名不匹配")
    mime_type = mimetypes.guess_type(safe_filename)[0] or "application/octet-stream"
    return suffix, mime_type


def validated_achievement_edit_fields(fields: dict[str, str]) -> dict[str, str]:
    achievement_type = fields.get("type", "paper").strip()
    if achievement_type not in VALID_TYPES:
        raise ValueError("成果类型不正确")
    year = fields.get("year", "").strip()
    if not re.fullmatch(r"(?:19|20)\d{2}", year):
        raise ValueError("请输入有效的成果年份")
    title = normalize_metadata(fields.get("title", ""))
    if not title:
        raise ValueError("成果题目不能为空")
    return {
        "type": achievement_type,
        "year": year,
        "title": title,
        "authorLine": normalize_metadata(fields.get("authorLine", "")),
        "authors": normalize_metadata(fields.get("authors", "")),
        "journal": normalize_metadata(fields.get("journal", "")),
        "citation": normalize_metadata(fields.get("citation", "")),
        "doi": normalize_metadata(fields.get("doi", "")),
    }


def validated_news_edit_fields(fields: dict[str, str]) -> dict[str, str]:
    category = fields.get("category", "other").strip()
    if category not in VALID_NEWS_TYPES:
        raise ValueError("动态类型不正确")
    raw_date = fields.get("date", "").strip()
    try:
        event_date = datetime.strptime(raw_date, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError("请输入有效的动态日期") from exc
    if not 1900 <= event_date.year <= 2100:
        raise ValueError("动态日期年份应在 1900 至 2100 之间")
    title = normalize_metadata(fields.get("title", ""))
    summary = normalize_metadata(fields.get("summary", ""))
    if not title or not summary:
        raise ValueError("动态标题和摘要不能为空")
    if len(title) > 240 or len(summary) > 1200:
        raise ValueError("动态标题或摘要超过允许长度")
    return {"category": category, "date": raw_date, "title": title, "summary": summary}


class AchievementRequestHandler(SimpleHTTPRequestHandler):
    server_version = "ResearchGroupContentManager/4.0"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def log_message(self, format: str, *args: Any) -> None:
        print(f"[{self.log_date_time_string()}] {format % args}")

    def end_headers(self) -> None:
        if CLOUD_CONFIG is not None:
            public_site = urlparse(CLOUD_CONFIG.public_site_url)
            public_origin = f"{public_site.scheme}://{public_site.netloc}"
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "same-origin")
            self.send_header(
                "Content-Security-Policy",
                f"default-src 'self'; img-src 'self' data: blob: {public_origin}; "
                "style-src 'self'; script-src 'self'; connect-src 'self'; "
                "base-uri 'self'; form-action 'self'; frame-ancestors 'none'",
            )
            self.send_header(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )
        super().end_headers()

    def send_json(
        self,
        payload: dict[str, Any] | list[dict[str, Any]],
        status: HTTPStatus = HTTPStatus.OK,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        encoded = json.dumps(
            payload,
            ensure_ascii=False,
        ).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(encoded)

    def send_api_error(
        self,
        message: str,
        status: HTTPStatus = HTTPStatus.BAD_REQUEST,
    ) -> None:
        self.send_json({"ok": False, "message": message}, status)

    def redirect(self, location: str, status: HTTPStatus = HTTPStatus.FOUND) -> None:
        self.send_response(status)
        self.send_header("Location", location)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def is_authenticated(self) -> bool:
        if CLOUD_CONFIG is None:
            return True
        return bool(
            session_username(self.headers.get("Cookie", ""), CLOUD_CONFIG)
        )

    def same_origin_request(self) -> bool:
        if CLOUD_CONFIG is None:
            return True
        origin = self.headers.get("Origin", "")
        if not origin:
            return False
        parsed = urlparse(origin)
        forwarded_proto = self.headers.get("X-Forwarded-Proto", "https")
        expected = f"{forwarded_proto}://{self.headers.get('Host', '')}"
        supplied = f"{parsed.scheme}://{parsed.netloc}"
        return hmac.compare_digest(supplied, expected)

    def cloud_repository(self) -> GitHubRepository:
        if CLOUD_REPOSITORY is None:
            raise ValueError("云端仓库客户端尚未初始化")
        return CLOUD_REPOSITORY

    def records_for_response(
        self, records: list[dict[str, Any]], path_field: str
    ) -> list[dict[str, Any]]:
        if CLOUD_CONFIG is None:
            return records
        normalized = []
        for record in records:
            item = dict(record)
            path = str(item.get(path_field, "")).strip()
            if path:
                item[path_field] = CLOUD_CONFIG.public_url(path)
            normalized.append(item)
        return normalized

    def handle_login(self) -> None:
        if CLOUD_CONFIG is None:
            self.send_api_error("本地模式不需要登录", HTTPStatus.NOT_FOUND)
            return
        if not self.same_origin_request():
            self.send_api_error("请求来源校验失败", HTTPStatus.FORBIDDEN)
            return
        address = self.client_address[0]
        if LOGIN_RATE_LIMITER.is_blocked(address):
            self.send_api_error(
                "登录失败次数过多，请 15 分钟后再试",
                HTTPStatus.TOO_MANY_REQUESTS,
            )
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise ValueError("请求长度不正确") from exc
        if not 0 < length <= 16 * 1024:
            raise ValueError("登录请求大小不正确")
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("登录请求格式不正确") from exc
        username = str(payload.get("username", ""))
        password = str(payload.get("password", ""))
        username_ok = hmac.compare_digest(username, CLOUD_CONFIG.username)
        password_ok = verify_password(password, CLOUD_CONFIG.password_hash)
        if not (username_ok and password_ok):
            LOGIN_RATE_LIMITER.record_failure(address)
            self.send_api_error("用户名或密码不正确", HTTPStatus.UNAUTHORIZED)
            return
        LOGIN_RATE_LIMITER.clear(address)
        session = create_session_cookie(CLOUD_CONFIG)
        self.send_json(
            {"ok": True, "message": "登录成功"},
            extra_headers={
                "Set-Cookie": (
                    f"admin_session={session}; Path=/; Max-Age=43200; "
                    "HttpOnly; Secure; SameSite=Strict"
                )
            },
        )

    def handle_logout(self) -> None:
        self.send_json(
            {"ok": True, "message": "已安全退出"},
            extra_headers={
                "Set-Cookie": (
                    "admin_session=; Path=/; Max-Age=0; "
                    "HttpOnly; Secure; SameSite=Strict"
                )
            },
        )

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if CLOUD_CONFIG is not None:
            if path == "/healthz":
                self.send_json({"ok": True, "service": "admin"})
                return
            if path in {"/", "/admin"}:
                self.redirect(
                    "/admin-dashboard.html"
                    if self.is_authenticated()
                    else "/admin-login.html"
                )
                return
            if path == "/api/session":
                authenticated = self.is_authenticated()
                self.send_json(
                    {
                        "ok": True,
                        "authenticated": authenticated,
                        "username": CLOUD_CONFIG.username if authenticated else "",
                        "publicSiteUrl": CLOUD_CONFIG.public_site_url,
                    }
                )
                return
            if path == "/admin-login.html":
                if self.is_authenticated():
                    self.redirect("/admin-dashboard.html")
                    return
                super().do_GET()
                return
            if path in {"/CSS/achievement-manager.css", "/JS/admin-login.js"}:
                super().do_GET()
                return
            if not self.is_authenticated():
                if path.startswith("/api/"):
                    self.send_api_error("请先登录管理员后台", HTTPStatus.UNAUTHORIZED)
                else:
                    self.redirect("/admin-login.html")
                return
            if path not in CLOUD_ALLOWED_STATIC_FILES and not path.startswith("/api/"):
                self.send_error(HTTPStatus.NOT_FOUND)
                return
        if path == "/api/achievements":
            try:
                records = (
                    self.cloud_repository().read_json_list("data/achievements.json")
                    if CLOUD_CONFIG is not None
                    else load_achievements()
                )
                self.send_json(
                    {
                        "ok": True,
                        "records": self.records_for_response(records, "pdf"),
                    }
                )
            except (ValueError, GitHubError) as exc:
                self.send_api_error(
                    str(exc),
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                )
            return
        if path == "/api/news":
            try:
                records = (
                    self.cloud_repository().read_json_list("data/news.json")
                    if CLOUD_CONFIG is not None
                    else load_news()
                )
                self.send_json(
                    {
                        "ok": True,
                        "records": self.records_for_response(records, "attachment"),
                    }
                )
            except (ValueError, GitHubError) as exc:
                self.send_api_error(
                    str(exc),
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                )
            return
        if path == "/api/members":
            try:
                records = (
                    self.cloud_repository().read_json_list("data/members.json")
                    if CLOUD_CONFIG is not None
                    else load_members()
                )
                self.send_json(
                    {
                        "ok": True,
                        "records": self.records_for_response(records, "photo"),
                    }
                )
            except (ValueError, GitHubError) as exc:
                self.send_api_error(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)
            return
        super().do_GET()

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        try:
            if path == "/api/login":
                self.handle_login()
                return
            if CLOUD_CONFIG is not None:
                if not self.is_authenticated():
                    self.send_api_error("请先登录管理员后台", HTTPStatus.UNAUTHORIZED)
                    return
                if not self.same_origin_request():
                    self.send_api_error("请求来源校验失败", HTTPStatus.FORBIDDEN)
                    return
                if path == "/api/logout":
                    self.handle_logout()
                    return
            fields, files = parse_multipart(self)
            file_item = files.get("file")

            if path == "/api/analyze":
                if not file_item:
                    raise ValueError("请选择 PDF 附件")
                filename, file_bytes = file_item
                result = analyze_pdf(file_bytes, filename, strict=False)
                self.send_json({"ok": True, "result": result})
                return

            if path == "/api/achievements":
                if not file_item:
                    raise ValueError("请选择 PDF 附件")
                filename, file_bytes = file_item
                self.save_new_achievement(fields, filename, file_bytes)
                return

            if path == "/api/news/analyze":
                if not file_item:
                    raise ValueError("请选择学术动态附件")
                filename, file_bytes = file_item
                result = analyze_news_attachment(file_bytes, filename)
                self.send_json({"ok": True, "result": result})
                return

            if path == "/api/news":
                if not file_item:
                    raise ValueError("请选择学术动态附件")
                filename, file_bytes = file_item
                self.save_new_news(fields, filename, file_bytes)
                return

            if path == "/api/members":
                self.save_new_member(fields, file_item)
                return

            self.send_api_error("接口不存在", HTTPStatus.NOT_FOUND)
        except (ValueError, GitHubError) as exc:
            self.send_api_error(str(exc))
        except Exception as exc:
            print(f"未处理错误：{exc!r}")
            self.send_api_error(
                "处理失败，请检查终端中的错误信息",
                HTTPStatus.INTERNAL_SERVER_ERROR,
            )

    def do_PUT(self) -> None:
        path = urlparse(self.path).path
        try:
            if CLOUD_CONFIG is not None:
                if not self.is_authenticated():
                    self.send_api_error("请先登录管理员后台", HTTPStatus.UNAUTHORIZED)
                    return
                if not self.same_origin_request():
                    self.send_api_error("请求来源校验失败", HTTPStatus.FORBIDDEN)
                    return
            fields, files = parse_multipart(self)
            record_id = fields.get("id", "").strip()
            if not record_id:
                raise ValueError("缺少要修改的记录编号")
            if path == "/api/achievements":
                self.update_achievement(record_id, fields)
                return
            if path == "/api/news":
                self.update_news(record_id, fields)
                return
            if path == "/api/members":
                self.update_member(record_id, fields, files.get("file"))
                return
            self.send_api_error("接口不存在", HTTPStatus.NOT_FOUND)
        except (ValueError, GitHubError) as exc:
            self.send_api_error(str(exc))
        except Exception as exc:
            print(f"未处理错误：{exc!r}")
            self.send_api_error(
                "处理失败，请检查终端中的错误信息",
                HTTPStatus.INTERNAL_SERVER_ERROR,
            )

    def save_new_achievement(
        self,
        fields: dict[str, str],
        original_filename: str,
        pdf_bytes: bytes,
    ) -> None:
        if CLOUD_CONFIG is not None:
            self.save_new_achievement_cloud(fields, original_filename, pdf_bytes)
            return
        if not pdf_bytes.startswith(b"%PDF"):
            raise ValueError("所选文件不是有效的 PDF")

        achievement_type = fields.get("type", "paper")
        if achievement_type not in VALID_TYPES:
            raise ValueError("成果类型不正确")

        year = fields.get("year", "").strip()
        if not re.fullmatch(r"(?:19|20)\d{2}", year):
            raise ValueError("请输入四位成果年份")

        title = fields.get("title", "").strip()
        if not title:
            raise ValueError("成果题目不能为空")

        record_id = (
            datetime.now().strftime("%Y%m%d%H%M%S")
            + "-"
            + uuid.uuid4().hex[:8]
        )
        year_folder = PDF_ROOT / year
        year_folder.mkdir(parents=True, exist_ok=True)
        stored_filename = f"{record_id}.pdf"
        pdf_path = year_folder / stored_filename
        pdf_path.write_bytes(pdf_bytes)

        doi = fields.get("doi", "").strip()
        doi = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", doi)
        authors = normalize_authors_for_paper(
            fields.get("authors", ""),
            title,
        )
        author_line = normalize_authors_for_paper(
            fields.get("authorLine", "") or authors,
            title,
            3,
        )

        record = {
            "id": record_id,
            "type": achievement_type,
            "year": year,
            "title": title,
            "authorLine": author_line,
            "authors": authors,
            "journal": fields.get("journal", "").strip(),
            "citation": fields.get("citation", "").strip(),
            "doi": doi,
            "pdf": (
                f"files/achievements/{year}/{stored_filename}"
            ),
            "originalFilename": Path(original_filename).name,
            "addedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        }

        original_records: list[dict[str, Any]] = []
        records_loaded = False
        try:
            original_records = load_achievements()
            records_loaded = True
            updated_records = [*original_records, record]
            save_achievements(updated_records)
            insert_achievement_into_publications(record)
        except Exception:
            pdf_path.unlink(missing_ok=True)
            if records_loaded:
                save_achievements(original_records)
            raise

        self.send_json(
            {
                "ok": True,
                "message": "成果及 PDF 已保存",
                "record": record,
            },
            HTTPStatus.CREATED,
        )

    def save_new_achievement_cloud(
        self,
        fields: dict[str, str],
        original_filename: str,
        pdf_bytes: bytes,
    ) -> None:
        if not pdf_bytes.startswith(b"%PDF"):
            raise ValueError("所选文件不是有效的 PDF")
        achievement_type = fields.get("type", "paper")
        if achievement_type not in VALID_TYPES:
            raise ValueError("成果类型不正确")
        year = fields.get("year", "").strip()
        if not re.fullmatch(r"(?:19|20)\d{2}", year):
            raise ValueError("请输入四位成果年份")
        title = fields.get("title", "").strip()
        if not title:
            raise ValueError("成果题目不能为空")

        record_id = datetime.now().strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:8]
        stored_filename = f"{record_id}.pdf"
        relative_pdf = f"files/achievements/{year}/{stored_filename}"
        doi = re.sub(
            r"^https?://(?:dx\.)?doi\.org/", "", fields.get("doi", "").strip()
        )
        authors = normalize_authors_for_paper(fields.get("authors", ""), title)
        author_line = normalize_authors_for_paper(
            fields.get("authorLine", "") or authors, title, 3
        )
        digest = hashlib.sha256(pdf_bytes).hexdigest()
        record = {
            "id": record_id,
            "type": achievement_type,
            "year": year,
            "title": title,
            "authorLine": author_line,
            "authors": authors,
            "journal": fields.get("journal", "").strip(),
            "citation": fields.get("citation", "").strip(),
            "doi": doi,
            "pdf": relative_pdf,
            "originalFilename": Path(original_filename).name,
            "addedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
            "sourceSha256": digest,
        }

        repository = self.cloud_repository()
        with CONTENT_WRITE_LOCK:
            records = repository.read_json_list("data/achievements.json")
            if any(str(item.get("sourceSha256", "")) == digest for item in records):
                raise ValueError("该 PDF 已经发布过，不能重复添加")
            updated_records = [*records, record]
            page_source = repository.read_file("publications.html").decode("utf-8")
            updated_page = render_achievements_page(page_source, updated_records)
            commit_sha = repository.commit_files(
                {
                    relative_pdf: pdf_bytes,
                    "data/achievements.json": (
                        json.dumps(updated_records, ensure_ascii=False, indent=2) + "\n"
                    ).encode("utf-8"),
                    "publications.html": updated_page.encode("utf-8"),
                },
                f"管理员发布成果：{title[:60]}",
            )
        response_record = self.records_for_response([record], "pdf")[0]
        self.send_json(
            {
                "ok": True,
                "message": "成果已提交到 GitHub，公开网站正在自动更新",
                "record": response_record,
                "commit": commit_sha,
            },
            HTTPStatus.CREATED,
        )

    def save_new_news(
        self,
        fields: dict[str, str],
        original_filename: str,
        file_bytes: bytes,
    ) -> None:
        if CLOUD_CONFIG is not None:
            self.save_new_news_cloud(fields, original_filename, file_bytes)
            return
        safe_filename = Path(original_filename).name
        suffix = Path(safe_filename).suffix.lower()
        if suffix not in NEWS_ALLOWED_SUFFIXES:
            raise ValueError("学术动态附件格式不受支持")

        # 保存接口也重新解析一次，避免绕过浏览器端的附件校验。
        analyzed = analyze_news_attachment(file_bytes, safe_filename)
        category = fields.get("category", "other").strip()
        if category not in VALID_NEWS_TYPES:
            raise ValueError("动态类型不正确")

        raw_date = fields.get("date", "").strip()
        try:
            event_date = datetime.strptime(raw_date, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError("请输入有效的动态日期") from exc
        if not 1900 <= event_date.year <= 2100:
            raise ValueError("动态日期年份应在 1900 至 2100 之间")

        title = normalize_metadata(fields.get("title", ""))
        summary = normalize_metadata(fields.get("summary", ""))
        if not title:
            raise ValueError("动态标题不能为空")
        if not summary:
            raise ValueError("动态摘要不能为空")
        if len(title) > 240:
            raise ValueError("动态标题不能超过 240 个字符")
        if len(summary) > 1200:
            raise ValueError("动态摘要不能超过 1200 个字符")

        digest = hashlib.sha256(file_bytes).hexdigest()
        year = str(event_date.year)
        record_id = f"{event_date:%Y%m%d}-{digest[:12]}"
        year_folder = NEWS_FILE_ROOT / year
        stored_filename = f"{record_id}{suffix}"
        attachment_path = year_folder / stored_filename
        relative_attachment = f"files/news/{year}/{stored_filename}"

        with CONTENT_WRITE_LOCK:
            original_records = load_news()
            if any(
                str(record.get("sourceSha256", "")) == digest
                for record in original_records
            ):
                raise ValueError("该附件已经发布过，不能重复添加")
            if attachment_path.exists():
                raise ValueError("目标附件已存在，请检查是否重复发布")

            record = {
                "id": record_id,
                "category": category,
                "date": raw_date,
                "title": title,
                "summary": summary,
                "attachment": relative_attachment,
                "image": (
                    relative_attachment
                    if suffix in NEWS_IMAGE_SUFFIXES
                    else ""
                ),
                "originalFilename": safe_filename,
                "mimeType": str(analyzed.get("mimeType", "")),
                "addedAt": datetime.now().astimezone().isoformat(
                    timespec="seconds"
                ),
                "sourceSha256": digest,
            }

            year_folder.mkdir(parents=True, exist_ok=True)
            attachment_path.write_bytes(file_bytes)
            try:
                updated_records = [*original_records, record]
                save_news(updated_records)
                sync_news_to_page(updated_records)
            except Exception:
                attachment_path.unlink(missing_ok=True)
                save_news(original_records)
                sync_news_to_page(original_records)
                raise

        self.send_json(
            {
                "ok": True,
                "message": "学术动态及附件已保存",
                "record": record,
            },
            HTTPStatus.CREATED,
        )

    def save_new_news_cloud(
        self,
        fields: dict[str, str],
        original_filename: str,
        file_bytes: bytes,
    ) -> None:
        safe_filename = Path(original_filename).name
        suffix = Path(safe_filename).suffix.lower()
        if suffix not in NEWS_ALLOWED_SUFFIXES:
            raise ValueError("学术动态附件格式不受支持")
        analyzed = analyze_news_attachment(file_bytes, safe_filename)
        category = fields.get("category", "other").strip()
        if category not in VALID_NEWS_TYPES:
            raise ValueError("动态类型不正确")
        raw_date = fields.get("date", "").strip()
        try:
            event_date = datetime.strptime(raw_date, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError("请输入有效的动态日期") from exc
        if not 1900 <= event_date.year <= 2100:
            raise ValueError("动态日期年份应在 1900 至 2100 之间")
        title = normalize_metadata(fields.get("title", ""))
        summary = normalize_metadata(fields.get("summary", ""))
        if not title:
            raise ValueError("动态标题不能为空")
        if not summary:
            raise ValueError("动态摘要不能为空")
        if len(title) > 240:
            raise ValueError("动态标题不能超过 240 个字符")
        if len(summary) > 1200:
            raise ValueError("动态摘要不能超过 1200 个字符")

        digest = hashlib.sha256(file_bytes).hexdigest()
        year = str(event_date.year)
        record_id = f"{event_date:%Y%m%d}-{digest[:12]}"
        stored_filename = f"{record_id}{suffix}"
        relative_attachment = f"files/news/{year}/{stored_filename}"
        record = {
            "id": record_id,
            "category": category,
            "date": raw_date,
            "title": title,
            "summary": summary,
            "attachment": relative_attachment,
            "image": relative_attachment if suffix in NEWS_IMAGE_SUFFIXES else "",
            "originalFilename": safe_filename,
            "mimeType": str(analyzed.get("mimeType", "")),
            "addedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
            "sourceSha256": digest,
        }

        repository = self.cloud_repository()
        with CONTENT_WRITE_LOCK:
            records = repository.read_json_list("data/news.json")
            if any(str(item.get("sourceSha256", "")) == digest for item in records):
                raise ValueError("该附件已经发布过，不能重复添加")
            updated_records = [*records, record]
            page_source = repository.read_file("news.html").decode("utf-8")
            updated_page = render_news_page(page_source, updated_records)
            commit_sha = repository.commit_files(
                {
                    relative_attachment: file_bytes,
                    "data/news.json": (
                        json.dumps(updated_records, ensure_ascii=False, indent=2) + "\n"
                    ).encode("utf-8"),
                    "news.html": updated_page.encode("utf-8"),
                },
                f"管理员发布学术动态：{title[:60]}",
            )
        response_record = self.records_for_response([record], "attachment")[0]
        self.send_json(
            {
                "ok": True,
                "message": "学术动态已提交到 GitHub，公开网站正在自动更新",
                "record": response_record,
                "commit": commit_sha,
            },
            HTTPStatus.CREATED,
        )

    def save_new_member(
        self,
        fields: dict[str, str],
        file_item: tuple[str, bytes] | None,
    ) -> None:
        if not file_item:
            raise ValueError("新增团队成员时请上传照片")
        original_filename, photo_bytes = file_item
        suffix, mime_type = validate_member_photo(original_filename, photo_bytes)
        values = validated_member_fields(fields)
        record_id = f"member-{uuid.uuid4().hex[:12]}"
        relative_photo = f"images/members/uploads/{record_id}{suffix}"
        record = {
            "id": record_id,
            **values,
            "photo": relative_photo,
            "originalFilename": Path(original_filename).name,
            "mimeType": mime_type,
            "addedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        if CLOUD_CONFIG is not None:
            repository = self.cloud_repository()
            with CONTENT_WRITE_LOCK:
                records = repository.read_json_list("data/members.json")
                updated_records = [*records, record]
                page_source = repository.read_file("members.html").decode("utf-8")
                updated_page = render_members_page(page_source, updated_records)
                commit_sha = repository.commit_files(
                    {
                        relative_photo: photo_bytes,
                        "data/members.json": (
                            json.dumps(updated_records, ensure_ascii=False, indent=2) + "\n"
                        ).encode("utf-8"),
                        "members.html": updated_page.encode("utf-8"),
                    },
                    f"管理员新增团队成员：{values['name'][:40]}",
                )
            response_record = self.records_for_response([record], "photo")[0]
            self.send_json(
                {
                    "ok": True,
                    "message": "团队成员已提交到 GitHub，公开网站正在自动更新",
                    "record": response_record,
                    "commit": commit_sha,
                },
                HTTPStatus.CREATED,
            )
            return

        photo_path = ROOT / relative_photo
        with CONTENT_WRITE_LOCK:
            original_records = load_members()
            photo_path.parent.mkdir(parents=True, exist_ok=True)
            photo_path.write_bytes(photo_bytes)
            try:
                updated_records = [*original_records, record]
                save_members(updated_records)
                sync_members_to_page(updated_records)
            except Exception:
                photo_path.unlink(missing_ok=True)
                save_members(original_records)
                sync_members_to_page(original_records)
                raise
        self.send_json(
            {"ok": True, "message": "团队成员及照片已保存", "record": record},
            HTTPStatus.CREATED,
        )

    def update_member(
        self,
        record_id: str,
        fields: dict[str, str],
        file_item: tuple[str, bytes] | None,
    ) -> None:
        values = validated_member_fields(fields)
        new_photo: tuple[str, bytes, str, str] | None = None
        if file_item:
            filename, photo_bytes = file_item
            suffix, mime_type = validate_member_photo(filename, photo_bytes)
            digest = hashlib.sha256(photo_bytes).hexdigest()[:10]
            relative_photo = f"images/members/uploads/{record_id}-{digest}{suffix}"
            new_photo = (relative_photo, photo_bytes, Path(filename).name, mime_type)

        def changed(records: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
            index = next(
                (i for i, item in enumerate(records) if str(item.get("id", "")) == record_id),
                -1,
            )
            if index < 0:
                raise ValueError("找不到要修改的团队成员")
            record = dict(records[index])
            record.update(values)
            record["editedAt"] = datetime.now().astimezone().isoformat(timespec="seconds")
            if new_photo:
                record.update(
                    {
                        "photo": new_photo[0],
                        "originalFilename": new_photo[2],
                        "mimeType": new_photo[3],
                    }
                )
            updated = list(records)
            updated[index] = record
            return updated, record

        if CLOUD_CONFIG is not None:
            repository = self.cloud_repository()
            with CONTENT_WRITE_LOCK:
                records = repository.read_json_list("data/members.json")
                updated_records, record = changed(records)
                page_source = repository.read_file("members.html").decode("utf-8")
                files = {
                    "data/members.json": (
                        json.dumps(updated_records, ensure_ascii=False, indent=2) + "\n"
                    ).encode("utf-8"),
                    "members.html": render_members_page(page_source, updated_records).encode("utf-8"),
                }
                if new_photo:
                    files[new_photo[0]] = new_photo[1]
                commit_sha = repository.commit_files(
                    files,
                    f"管理员修改团队成员：{values['name'][:40]}",
                )
            response_record = self.records_for_response([record], "photo")[0]
            self.send_json(
                {
                    "ok": True,
                    "message": "团队成员信息已更新，公开网站正在自动更新",
                    "record": response_record,
                    "commit": commit_sha,
                }
            )
            return

        with CONTENT_WRITE_LOCK:
            original_records = load_members()
            updated_records, record = changed(original_records)
            photo_path = ROOT / new_photo[0] if new_photo else None
            if photo_path and new_photo:
                photo_path.parent.mkdir(parents=True, exist_ok=True)
                photo_path.write_bytes(new_photo[1])
            try:
                save_members(updated_records)
                sync_members_to_page(updated_records)
            except Exception:
                if photo_path:
                    photo_path.unlink(missing_ok=True)
                save_members(original_records)
                sync_members_to_page(original_records)
                raise
        self.send_json({"ok": True, "message": "团队成员信息已更新", "record": record})

    def update_achievement(self, record_id: str, fields: dict[str, str]) -> None:
        values = validated_achievement_edit_fields(fields)

        def changed(records: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
            index = next(
                (i for i, item in enumerate(records) if str(item.get("id", "")) == record_id),
                -1,
            )
            if index < 0:
                raise ValueError("找不到要修改的成果")
            record = dict(records[index])
            record.update(values)
            record["editedAt"] = datetime.now().astimezone().isoformat(timespec="seconds")
            updated = list(records)
            updated[index] = record
            return updated, record

        if CLOUD_CONFIG is not None:
            repository = self.cloud_repository()
            with CONTENT_WRITE_LOCK:
                records = repository.read_json_list("data/achievements.json")
                updated_records, record = changed(records)
                page_source = repository.read_file("publications.html").decode("utf-8")
                commit_sha = repository.commit_files(
                    {
                        "data/achievements.json": (
                            json.dumps(updated_records, ensure_ascii=False, indent=2) + "\n"
                        ).encode("utf-8"),
                        "publications.html": render_achievements_page(
                            page_source, updated_records
                        ).encode("utf-8"),
                    },
                    f"管理员修改成果：{values['title'][:60]}",
                )
            response_record = self.records_for_response([record], "pdf")[0]
            self.send_json(
                {
                    "ok": True,
                    "message": "成果信息已更新，公开网站正在自动更新",
                    "record": response_record,
                    "commit": commit_sha,
                }
            )
            return
        with CONTENT_WRITE_LOCK:
            original_records = load_achievements()
            updated_records, record = changed(original_records)
            try:
                save_achievements(updated_records)
                sync_achievements_to_publications(updated_records)
            except Exception:
                save_achievements(original_records)
                sync_achievements_to_publications(original_records)
                raise
        self.send_json({"ok": True, "message": "成果信息已更新", "record": record})

    def update_news(self, record_id: str, fields: dict[str, str]) -> None:
        values = validated_news_edit_fields(fields)

        def changed(records: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
            index = next(
                (i for i, item in enumerate(records) if str(item.get("id", "")) == record_id),
                -1,
            )
            if index < 0:
                raise ValueError("找不到要修改的学术动态")
            record = dict(records[index])
            record.update(values)
            record.pop("displayLabel", None)
            record.pop("imageAlt", None)
            record["editedAt"] = datetime.now().astimezone().isoformat(timespec="seconds")
            updated = list(records)
            updated[index] = record
            return updated, record

        if CLOUD_CONFIG is not None:
            repository = self.cloud_repository()
            with CONTENT_WRITE_LOCK:
                records = repository.read_json_list("data/news.json")
                updated_records, record = changed(records)
                page_source = repository.read_file("news.html").decode("utf-8")
                commit_sha = repository.commit_files(
                    {
                        "data/news.json": (
                            json.dumps(updated_records, ensure_ascii=False, indent=2) + "\n"
                        ).encode("utf-8"),
                        "news.html": render_news_page(page_source, updated_records).encode("utf-8"),
                    },
                    f"管理员修改学术动态：{values['title'][:60]}",
                )
            response_record = self.records_for_response([record], "attachment")[0]
            self.send_json(
                {
                    "ok": True,
                    "message": "学术动态已更新，公开网站正在自动更新",
                    "record": response_record,
                    "commit": commit_sha,
                }
            )
            return
        with CONTENT_WRITE_LOCK:
            original_records = load_news()
            updated_records, record = changed(original_records)
            try:
                save_news(updated_records)
                sync_news_to_page(updated_records)
            except Exception:
                save_news(original_records)
                sync_news_to_page(original_records)
                raise
        self.send_json({"ok": True, "message": "学术动态已更新", "record": record})


def main() -> None:
    global CLOUD_CONFIG, CLOUD_REPOSITORY
    parser = argparse.ArgumentParser(description="启动网站内容附件管理器")
    parser.add_argument("--port", type=int)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument(
        "--cloud",
        action="store_true",
        help="以 Render 云端管理员后台模式启动",
    )
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument(
        "--prepare-incoming",
        action="store_true",
        help="识别 GitHub 上传的 PDF 并生成待人工确认 JSON",
    )
    actions.add_argument(
        "--publish-reviewed",
        nargs="?",
        const="",
        metavar="PDF文件名",
        help="发布已具备同名审核 JSON 的 PDF；不填文件名时发布全部",
    )
    actions.add_argument(
        "--process-incoming",
        action="store_true",
        help="旧命令兼容项：仅生成审核 JSON，不再直接发布",
    )
    actions.add_argument(
        "--prepare-incoming-news",
        action="store_true",
        help="识别 GitHub 上传的学术动态附件并生成待人工确认 JSON",
    )
    actions.add_argument(
        "--publish-reviewed-news",
        nargs="?",
        const="",
        metavar="附件文件名",
        help="发布已具备同名审核 JSON 的动态附件；不填时发布全部",
    )
    args = parser.parse_args()

    try:
        if args.prepare_incoming or args.process_incoming:
            prepare_incoming_reviews()
            return
        if args.publish_reviewed is not None:
            publish_reviewed_achievements(args.publish_reviewed)
            return
        if args.prepare_incoming_news:
            prepare_incoming_news_reviews()
            return
        if args.publish_reviewed_news is not None:
            publish_reviewed_news(args.publish_reviewed_news)
            return
    except ValueError as exc:
        parser.exit(1, f"错误：{exc}\n")

    if args.cloud:
        try:
            CLOUD_CONFIG = CloudConfig.from_environment()
        except ValueError as exc:
            parser.exit(1, f"云端配置错误：{exc}\n")
        CLOUD_REPOSITORY = GitHubRepository(CLOUD_CONFIG)
    else:
        ensure_storage()

    port = args.port or int(os.environ.get("PORT", "8770"))
    host = "0.0.0.0" if args.cloud else "127.0.0.1"
    server = ThreadingHTTPServer(
        (host, port),
        AchievementRequestHandler,
    )
    manager_url = f"http://127.0.0.1:{port}/admin-dashboard.html"
    print("网站内容附件管理器已启动：" if not args.cloud else "Render 管理员后台已启动：")
    print(manager_url)
    if not args.cloud:
        print("完成后在此窗口按 Ctrl+C 关闭。")

    if not args.cloud and not args.no_browser:
        threading.Timer(
            0.6,
            open_manager_page,
            args=(manager_url,),
        ).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n网站内容附件管理器已关闭。")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
