#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
每日学术与市场前沿情报邮件推送脚本
覆盖方向：创新、发明人流动、国际金融、全球供应链
特点：
1. 纯 Python 标准库实现，无需 pip install 任何第三方包；
2. 自动抓取 10 个国际权威一手信源的 RSS / Atom 订阅；
3. 支持调用 Gemini API 自动筛选、翻译并提炼“核心事件 + 经济学机制 + 数据线索”；
4. 若未配置 API Key，自动降级为排版精美的原始双语资讯汇总邮件；
5. 支持 QQ 邮箱、163 邮箱、Gmail、Outlook 等标准 SMTP 服务，配合 GitHub Actions 免费每日定时推送。
"""

import os
import re
import ssl
import json
import html
import smtplib
import urllib.request
import urllib.error
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.header import Header
from email.utils import parsedate_to_datetime

# =========================================================
# 1. 核心一手信源配置（按四大研究方向分组）
# =========================================================
RSS_FEEDS = [
    # 创新与发明人流动
    {
        "category": "创新与发明人流动",
        "name": "MIT Technology Review",
        "url": "https://www.technologyreview.com/feed/",
        "limit": 4,
    },
    {
        "category": "创新与发明人流动",
        "name": "Patently-O (专利政策与判例)",
        "url": "https://patentlyo.com/feed",
        "limit": 4,
    },
    # 国际金融与跨境资本
    {
        "category": "国际金融与跨境资本",
        "name": "IMF Blog",
        "url": "https://www.imf.org/en/Blogs/rss",
        "limit": 4,
    },
    {
        "category": "国际金融与跨境资本",
        "name": "BIS Research & Publications",
        "url": "https://www.bis.org/doclist/bis_fsi_publs.rss",
        "limit": 4,
    },
    {
        "category": "国际金融与跨境资本",
        "name": "The Economist (Finance & Economics)",
        "url": "https://www.economist.com/finance-and-economics/rss.xml",
        "limit": 4,
    },
    # 全球供应链与贸易
    {
        "category": "全球供应链与贸易",
        "name": "PIIE (彼得森国际经济研究所)",
        "url": "https://www.piie.com/rss.xml",
        "limit": 4,
    },
    {
        "category": "全球供应链与贸易",
        "name": "NY Fed · Liberty Street Economics",
        "url": "https://libertystreeteconomics.newyorkfed.org/feed/",
        "limit": 4,
    },
    {
        "category": "全球供应链与贸易",
        "name": "Financial Times · Global Economy",
        "url": "https://www.ft.com/global-economy?format=rss",
        "limit": 4,
    },
    # 学术前沿
    {
        "category": "学术前沿 (NBER / VoxEU)",
        "name": "VoxEU (CEPR)",
        "url": "https://cepr.org/rss/vox-content",
        "limit": 5,
    },
    {
        "category": "学术前沿 (NBER / VoxEU)",
        "name": "NBER New Working Papers",
        "url": "https://www.nber.org/rss/new.xml",
        "limit": 8,
    },
]

# 请求头，防止部分网站拦截默认 Python-urllib
HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*",
}


# =========================================================
# 2. RSS / Atom 抓取与解析模块（零第三方依赖）
# =========================================================
def clean_html_text(raw_text: str, max_len: int = 280) -> str:
    """去除 HTML 标签、解码实体并压缩空白字符。"""
    if not raw_text:
        return ""
    text = re.sub(r"<[^>]+>", " ", raw_text)
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > max_len:
        return text[: max_len - 3] + "..."
    return text


def strip_ns(tag: str) -> str:
    """去除 XML 标签中的命名空间前缀。"""
    return tag.split("}", 1)[-1] if "}" in tag else tag


def parse_date_safe(date_str: str) -> str:
    """尽量将 RSS/Atom 日期标准化为 YYYY-MM-DD。"""
    if not date_str:
        return ""
    date_str = date_str.strip()
    # 尝试 RFC 2822 (RSS)
    try:
        dt = parsedate_to_datetime(date_str)
        return dt.strftime("%Y-%m-%d")
    except Exception:
        pass
    # 尝试 ISO 8601 (Atom / RDF)
    match = re.search(r"(\d{4}-\d{2}-\d{2})", date_str)
    if match:
        return match.group(1)
    return date_str[:16]


def fetch_single_feed(feed_cfg: dict, timeout: int = 20) -> list:
    """抓取并解析单个 RSS/Atom 源，返回标准化的条目列表。"""
    items = []
    req = urllib.request.Request(feed_cfg["url"], headers=HTTP_HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            xml_bytes = resp.read()
    except Exception as exc:
        print(f"[WARN] 抓取失败 ({feed_cfg['name']}): {exc}")
        return items

    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        print(f"[WARN] XML 解析失败 ({feed_cfg['name']}): {exc}")
        return items

    # 兼容 RSS 2.0 (<item>)、RDF (<item>) 与 Atom (<entry>)
    nodes = [el for el in root.iter() if strip_ns(el.tag) in ("item", "entry")]

    for node in nodes[: feed_cfg.get("limit", 4)]:
        title = ""
        link = ""
        summary = ""
        pub_date = ""

        for child in node:
            tag = strip_ns(child.tag).lower()
            text = (child.text or "").strip()

            if tag == "title" and not title:
                title = clean_html_text(text, max_len=200)
            elif tag == "link" and not link:
                # Atom 的链接通常在 href 属性中
                href = child.attrib.get("href", "").strip()
                link = href if href else text
            elif tag in ("description", "summary", "content") and not summary:
                summary = clean_html_text(text, max_len=320)
            elif tag in ("pubdate", "published", "updated", "date") and not pub_date:
                pub_date = parse_date_safe(text)

        if title and link:
            items.append(
                {
                    "category": feed_cfg["category"],
                    "source": feed_cfg["name"],
                    "title": title,
                    "link": link,
                    "summary": summary,
                    "date": pub_date,
                }
            )
    return items


def collect_all_feeds() -> list:
    """汇总全部信源的最新条目。"""
    all_items = []
    for cfg in RSS_FEEDS:
        fetched = fetch_single_feed(cfg)
        print(f"[INFO] {cfg['name']}: 获取 {len(fetched)} 条")
        all_items.extend(fetched)
    return all_items


# =========================================================
# 3. Gemini AI 精编简报模块（可选，支持自动降级）
# =========================================================
def generate_ai_briefing(items: list, today_str: str) -> str:
    """
    调用 Gemini API 对抓取的原始资讯进行筛选、翻译与经济学机制提炼。
    若未配置 GEMINI_API_KEY 或调用失败，返回空字符串以触发原始列表降级模式。
    """
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key or not items:
        return ""

    model = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip()
    endpoint = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:generateContent?key={api_key}"
    )

    # 精简喂给模型的上下文
    feed_lines = []
    for idx, it in enumerate(items, 1):
        feed_lines.append(
            f"[{idx}] 分类:{it['category']} | 来源:{it['source']} | 日期:{it['date']}\n"
            f"标题: {it['title']}\n"
            f"摘要: {it['summary']}\n"
            f"链接: {it['link']}"
        )
    raw_context = "\n\n".join(feed_lines)

    prompt = f"""今天是 {today_str}。你是一位资深经济学与金融学顶刊研究员，研究方向聚焦于：
1. 创新与专利（Innovation & Patents）
2. 发明人流动与人才迁移（Inventor Mobility & High-skilled Migration）
3. 国际金融与跨境资本流动（International Finance & Cross-border Banking）
4. 全球供应链、贸易摩擦与生产网络（Global Supply Chains & Production Networks）

以下是今天从国际权威媒体、央行与学术平台抓取的最新条目：
{raw_context}

请你从中精选出**最具有研究价值或市场信号意义的 6 至 10 条**，按上述四个主题归类（若某个主题今日无高度相关条目，可合并或注明“今日暂无重磅更新”），直接输出**干净的 HTML 片段**（不要包含 ```html 标记，不要包含 <html>/<body> 标签，只输出内容区块）。

每条精选内容请严格采用以下结构：
- 用中文给出精炼标题，并将原链接做成可点击的 `<a href="...">`；
- 标明来源与日期；
- **核心事实**：1-2 句说清发生了什么或论文核心结论；
- **机制与研究启发**：1 句点出背后的经济学机制、潜在政策冲击（DID/IV）或微观数据线索。

请同时在最顶部增加一个简短的【今日核心洞察】小框（2-3 句话概括今天最值得留意的 1-2 个交叉信号）。
"""

    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.3,
        },
    }

    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
        html_fragment = "".join(p.get("text", "") for p in parts).strip()
        # 清理可能误带的代码块围栏
        html_fragment = re.sub(r"^```html\s*", "", html_fragment, flags=re.IGNORECASE)
        html_fragment = re.sub(r"\s*```$", "", html_fragment)
        return html_fragment
    except Exception as exc:
        print(f"[WARN] Gemini 摘要生成失败，将自动降级为原始信源汇总: {exc}")
        return ""


# =========================================================
# 4. 邮件 HTML 渲染模块
# =========================================================
def build_raw_items_html(items: list) -> str:
    """将抓取的原始 RSS 条目按分类渲染为整洁的 HTML 列表。"""
    grouped = {}
    for it in items:
        grouped.setdefault(it["category"], []).append(it)

    blocks = []
    for cat, cat_items in grouped.items():
        li_html = []
        for it in cat_items:
            safe_title = html.escape(it["title"])
            safe_link = html.escape(it["link"])
            safe_src = html.escape(it["source"])
            safe_date = html.escape(it["date"])
            safe_sum = html.escape(it["summary"])
            li_html.append(
                f"""
                <li style="margin-bottom:12px; padding-bottom:10px; border-bottom:1px solid #f1f5f9;">
                    <div style="font-size:14px; font-weight:600; line-height:1.45;">
                        <a href="{safe_link}" style="color:#1e3a5f; text-decoration:none;">{safe_title}</a>
                    </div>
                    <div style="font-size:12px; color:#64748b; margin:3px 0 4px 0;">
                        来源：{safe_src}{(' · ' + safe_date) if safe_date else ''}
                    </div>
                    {f'<div style="font-size:13px; color:#475569; line-height:1.55;">{safe_sum}</div>' if safe_sum else ''}
                </li>
                """
            )
        blocks.append(
            f"""
            <div style="margin-top:22px;">
                <h3 style="font-size:15px; color:#0f172a; border-left:4px solid #1e3a5f; padding-left:10px; margin:0 0 12px 0;">
                    {html.escape(cat)}
                </h3>
                <ul style="list-style:none; padding:0; margin:0;">
                    {''.join(li_html)}
                </ul>
            </div>
            """
        )
    return "\n".join(blocks)


def build_email_html(today_str: str, ai_html: str, items: list) -> str:
    """组装最终发送的完整响应式 HTML 邮件。"""
    if ai_html:
        main_section = f"""
        <div style="font-size:14px; color:#334155; line-height:1.7;">
            {ai_html}
        </div>
        <hr style="border:none; border-top:1px solid #e2e8f0; margin:28px 0;">
        <details style="font-size:13px; color:#475569;">
            <summary style="cursor:pointer; font-weight:600; color:#1e3a5f; margin-bottom:10px;">
                展开查看今日全部原始抓取列表（共 {len(items)} 条）
            </summary>
            {build_raw_items_html(items)}
        </details>
        """
    else:
        main_section = f"""
        <div style="background:#f8fafc; border:1px solid #e2e8f0; border-radius:8px; padding:12px 14px; font-size:13px; color:#475569; margin-bottom:18px;">
            当前为<strong>直出信源模式</strong>（未配置 GEMINI_API_KEY 或 AI 服务暂不可用）。以下为今日从 10 个权威源自动抓取的最新条目：
        </div>
        {build_raw_items_html(items)}
        """

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<title>每日研究前沿简报 - {today_str}</title>
</head>
<body style="margin:0; padding:0; background-color:#f1f5f9; font-family:-apple-system, BlinkMacSystemFont, 'Segoe UI', 'PingFang SC', 'Microsoft YaHei', sans-serif;">
    <div style="max-width:720px; margin:24px auto; background:#ffffff; border-radius:14px; overflow:hidden; border:1px solid #e2e8f0; box-shadow:0 4px 12px rgba(15,23,42,0.05);">
        <!-- 顶部页眉 -->
        <div style="background:#0f172a; color:#ffffff; padding:22px 26px;">
            <div style="font-size:12px; letter-spacing:1px; color:#94a3b8; text-transform:uppercase;">
                Daily Research &amp; Market Intelligence
            </div>
            <h1 style="margin:6px 0 4px 0; font-size:20px; font-weight:700; color:#ffffff;">
                创新 · 发明人流动 · 国际金融 · 供应链 每日简报
            </h1>
            <div style="font-size:13px; color:#cbd5e1;">
                日期：{today_str} &nbsp;|&nbsp; 自动聚合 MIT Tech Review / Patently-O / IMF / BIS / PIIE / NY Fed / FT / VoxEU / NBER
            </div>
        </div>

        <!-- 正文区 -->
        <div style="padding:24px 26px;">
            {main_section}
        </div>

        <!-- 底部页脚 -->
        <div style="background:#f8fafc; padding:14px 26px; border-top:1px solid #e2e8f0; font-size:12px; color:#94a3b8; text-align:center;">
            本邮件由你的个人 GitHub Actions 自动化研究助手定时生成并发送 · 祝科研顺利
        </div>
    </div>
</body>
</html>
"""


# =========================================================
# 5. SMTP 邮件发送模块
# =========================================================
def send_email(subject: str, html_body: str) -> None:
    """通过环境变量配置的 SMTP 服务发送 HTML 邮件。"""
    smtp_host = os.environ.get("SMTP_HOST", "").strip()
    smtp_port = int(os.environ.get("SMTP_PORT", "465").strip())
    smtp_user = os.environ.get("SMTP_USER", "").strip()
    smtp_pass = os.environ.get("SMTP_PASS", "").strip()
    recipient = os.environ.get("RECIPIENT_EMAIL", smtp_user).strip()

    if not all([smtp_host, smtp_user, smtp_pass, recipient]):
        raise RuntimeError(
            "缺少必要的邮件环境变量，请检查：SMTP_HOST, SMTP_USER, SMTP_PASS, RECIPIENT_EMAIL"
        )

    msg = MIMEMultipart("alternative")
    msg["From"] = f"研究前沿助手 <{smtp_user}>"
    msg["To"] = recipient
    msg["Subject"] = Header(subject, "utf-8")
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    context = ssl.create_default_context()
    if smtp_port == 465:
        with smtplib.SMTP_SSL(smtp_host, smtp_port, context=context, timeout=30) as server:
            server.login(smtp_user, smtp_pass)
            server.sendmail(smtp_user, [r.strip() for r in recipient.split(",")], msg.as_string())
    else:
        with smtplib.SMTP(smtp_host, smtp_port, timeout=30) as server:
            server.starttls(context=context)
            server.login(smtp_user, smtp_pass)
            server.sendmail(smtp_user, [r.strip() for r in recipient.split(",")], msg.as_string())

    print(f"[SUCCESS] 每日简报邮件已成功发送至: {recipient}")


# =========================================================
# 6. 主入口
# =========================================================
def main() -> None:
    # 使用北京时间（UTC+8）标注日期
    bj_tz = timezone(timedelta(hours=8))
    today_str = datetime.now(bj_tz).strftime("%Y-%m-%d")
    print(f"[INFO] 开始生成 {today_str} 每日研究前沿简报...")

    items = collect_all_feeds()
    if not items:
        print("[ERROR] 所有 RSS 源均未获取到数据，终止本次发送。")
        return

    ai_html = generate_ai_briefing(items, today_str)
    email_html = build_email_html(today_str, ai_html, items)
    subject = f"【研究前沿每日简报】创新·发明人·国际金融·供应链 ({today_str})"

    # 本地预览测试模式：设置 DRY_RUN=1 可直接导出 HTML 检查效果而不发邮件
    if os.environ.get("DRY_RUN") == "1":
        out_path = "preview_digest.html"
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(email_html)
        print(f"[DRY_RUN] 已将邮件预览保存至 {out_path}")
        return

    send_email(subject, email_html)


if __name__ == "__main__":
    main()
