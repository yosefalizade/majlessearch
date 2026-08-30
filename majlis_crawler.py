"""
کرولر قابل مشاهده سایت rc.majlis.ir

نصب:
    python -m pip install playwright

نمایش مراجع تصویب:
    python majlis_crawler.py --list-references

اجرای همه صفحات:
    python majlis_crawler.py --keywords مالیات "تجارت الکترونیک"

فیلتر بر اساس مرجع:
    python majlis_crawler.py --keywords مالیات --references "مجلس شورای اسلامی"
"""

import argparse
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlparse

from playwright.sync_api import Page, sync_playwright


# =========================
# تنظیمات اصلی
# =========================

BASE_URL = "https://rc.majlis.ir"
SEARCH_URL = f"{BASE_URL}/fa/law/search"
DEFAULT_OUTPUT = "majlis_search_results3.json"
DEFAULT_KEYWORDS = ["مالیات", "تجارت الکترونیک"]
REQUEST_TIMEOUT = 60_000


def clean_text(value):
    """حذف فاصله‌های اضافه و خطوط خالی."""
    if not value:
        return ""

    value = value.replace("\xa0", " ")

    return "\n".join(
        re.sub(r"[ \t]+", " ", line).strip()
        for line in value.splitlines()
        if line.strip()
    ).strip()


def is_law_url(url):
    """تشخیص لینک صفحه قانون."""
    parsed = urlparse(url)

    return parsed.netloc.endswith("majlis.ir") and bool(
        re.search(r"/fa/law/(?:show/)?\d+", parsed.path)
    )


def wait_for_real_site(page):
    """انتظار برای عبور از صفحه انتقال یا بررسی امنیتی سایت."""
    page.wait_for_timeout(2500)

    body = clean_text(
        page.locator("body").inner_text(timeout=10000)
    )

    blocked_markers = (
        "Web Page Blocked",
        "The page cannot be displayed",
        "Attack ID",
        "در حال انتقال به سایت مورد نظر",
    )

    if any(marker in body for marker in blocked_markers):
        print("\nسایت صفحه انتقال یا امنیت را نشان داده است.")
        input("بعد از آماده شدن سایت در Chrome، Enter بزنید: ")

        page.reload(
            wait_until="domcontentloaded",
            timeout=REQUEST_TIMEOUT
        )

        page.wait_for_timeout(4000)


def find_search_input(page):
    """پیدا کردن فیلد جست‌وجوی سایت."""

    selectors = (
        "input[name='q']",
        "input[name*='search' i]",
        "input[id*='search' i]",
        "input[placeholder*='جست' i]",
        "input[placeholder*='عبارت' i]",
        "input[type='search']",
    )

    for selector in selectors:
        item = page.locator(selector).first

        if item.count() and item.is_visible():
            return item

    inputs = page.locator("input:visible")

    for index in range(inputs.count()):
        item = inputs.nth(index)
        input_type = (item.get_attribute("type") or "text").lower()

        if input_type in {"text", "search"}:
            return item

    raise RuntimeError("فیلد جست‌وجوی سایت پیدا نشد.")


def click_search(page):
    """کلیک روی دکمه جست‌وجو."""

    selectors = (
        "button[type='submit']",
        "input[type='submit']",
        "button:has-text('جست')",
        "a:has-text('جست')",
    )

    for selector in selectors:
        item = page.locator(selector).first

        if item.count() and item.is_visible():
            item.click()
            return

    raise RuntimeError("دکمه جست‌وجوی سایت پیدا نشد.")


def find_reference_select(page):
    """
    پیدا کردن مستقیم فیلد مرجع تصویب سایت.
    """

    # نام دقیق فیلد مرجع تصویب در سایت
    reference_select = page.locator(
        "select[name='lu_approve_reference']"
    ).first

    if reference_select.count():
        return reference_select

    print("فیلد مرجع تصویب پیدا نشد.")

    # نمایش اطلاعات همه فیلدهای کشویی برای بررسی
    selects = page.locator("select")

    print("\nفیلدهای کشویی موجود:")

    for index in range(selects.count()):
        item = selects.nth(index)

        options = [
            clean_text(option.inner_text())
            for option in item.locator("option").all()
        ]

        print(
            f"\nselect[{index}]"
            f" | id={item.get_attribute('id')}"
            f" | name={item.get_attribute('name')}"
            f" | تعداد گزینه‌ها={len(options)}"
        )

        # نمایش همه گزینه‌ها، بدون محدودیت ۲۰ مورد
        for option_index, option in enumerate(options, 1):
            print(f"{option_index}. {option}")

    return None



def get_reference_options(page):
    """خواندن گزینه‌های مرجع تصویب."""

    select = find_reference_select(page)

    if not select:
        return []

    result = []

    for option in select.locator("option").all():
        result.append(
            {
                "label": clean_text(option.inner_text()),
                "value": option.get_attribute("value") or "",
            }
        )

    return [
        item
        for item in result
        if item["label"]
    ]


def apply_reference_filter(page, references):
    """اعمال فیلتر مرجع تصویب."""

    if not references:
        return

    select = find_reference_select(page)

    if not select:
        raise RuntimeError(
            "فیلد کشویی مرجع تصویب پیدا نشد."
        )

    options = get_reference_options(page)
    selected_values = []

    for reference in references:
        match = next(
            (
                item
                for item in options
                if item["label"] == reference
                or item["value"] == reference
            ),
            None,
        )

        if not match:
            raise RuntimeError(
                f"مرجع «{reference}» پیدا نشد. "
                "ابتدا --list-references را اجرا کنید."
            )

        selected_values.append(match["value"])

    if select.get_attribute("multiple") is not None:
        select.select_option(selected_values)
    else:
        select.select_option(selected_values[0])


def collect_law_urls(page):
    """جمع‌آوری لینک‌های قوانین از صفحه فعلی."""

    urls = []

    for anchor in page.locator("a[href]").all():
        href = anchor.get_attribute("href")

        if not href:
            continue

        full_url = urljoin(BASE_URL, href)

        if is_law_url(full_url) and full_url not in urls:
            urls.append(full_url)

    return urls


def get_page_number(url, default=1):
    """استخراج شماره صفحه از URL."""

    query = parse_qs(urlparse(url).query)

    for key in ("page", "p", "pageNumber"):
        if query.get(key):
            try:
                return int(query[key][0])
            except ValueError:
                pass

    return default


def go_to_next_page(page, visited_pages):
    """
    رفتن به صفحه بعدی نتایج.

    لینک‌های زیر پشتیبانی می‌شوند:

    - rel="next"
    - متن «بعدی»
    - لینک شماره‌دار
    - پارامتر page
    - پارامتر p
    - پارامتر pageNumber
    """

    current_url = page.url
    current_page = get_page_number(current_url)

    candidates = []

    for anchor in page.locator("a[href]").all():
        href = anchor.get_attribute("href")

        if not href:
            continue

        full_url = urljoin(current_url, href)
        target_page = get_page_number(full_url, 0)

        if target_page <= current_page:
            continue

        text = clean_text(anchor.inner_text()).lower()
        classes = (
            anchor.get_attribute("class") or ""
        ).lower()

        rel = (
            anchor.get_attribute("rel") or ""
        ).lower()

        same_path = (
            urlparse(full_url).path
            == urlparse(current_url).path
        )

        is_pagination_link = (
            "pagination" in classes
            or "page" in classes
            or "next" in classes
            or "next" in rel
            or text in {
                "بعدی",
                "صفحه بعد",
                ">",
                "»",
                "next",
            }
            or (
                same_path
                and not is_law_url(full_url)
            )
        )

        if (
            is_pagination_link
            and full_url not in visited_pages
        ):
            candidates.append(
                (target_page, full_url)
            )

    if not candidates:
        return False

    target_page, target_url = min(candidates)

    print(
        f"  رفتن به صفحه نتایج "
        f"{target_page}: {target_url}"
    )

    page.goto(
        target_url,
        wait_until="domcontentloaded",
        timeout=REQUEST_TIMEOUT,
    )

    page.wait_for_timeout(1500)

    return page.url not in visited_pages


def extract_metadata(page):
    """
    استخراج تاریخ تصویب و مرجع تصویب.
    """

    metadata = {}

    selectors = (
        ".law-meta-container",
        ".law-meta",
        "[class*='meta']",
        "dl",
        ".detail-row",
        ".info-row",
    )

    for selector in selectors:
        for item in page.locator(selector).all():
            text = clean_text(item.inner_text())

            if ":" not in text:
                continue

            key, value = text.split(":", 1)

            key = clean_text(key).rstrip(":")
            value = clean_text(value)

            if key and value:
                metadata[key] = value

    def find_value(label):
        for key, value in metadata.items():
            if label in key:
                return value

        body = clean_text(
            page.locator("body").inner_text()
        )

        match = re.search(
            rf"{re.escape(label)}\s*:?\s*([^\n]+)",
            body,
        )

        if match:
            return clean_text(match.group(1))

        return ""

    return {
        "approval_date": find_value("تاریخ تصویب"),
        "approval_reference": find_value("مرجع تصویب"),
    }


def extract_law(page, url):
    """استخراج اطلاعات کامل یک قانون."""

    page.goto(
        url,
        wait_until="domcontentloaded",
        timeout=REQUEST_TIMEOUT,
    )

    wait_for_real_site(page)

    # استخراج عنوان
    title = ""

    for selector in (
        "h1.law-title",
        "h1",
        ".law-title",
    ):
        item = page.locator(selector).first

        if item.count():
            title = clean_text(item.inner_text())

            if title:
                break

    # استخراج شناسه قانون از URL
    law_id_match = re.search(
        r"/law/(?:show/)?(\d+)",
        url,
    )

    # استخراج تاریخ تصویب و مرجع تصویب
    metadata = extract_metadata(page)

    # استخراج متن کامل قانون
    full_text = ""

    for selector in (
        ".law_text",
        ".law-text",
        "[class*='law_text']",
        "article",
    ):
        item = page.locator(selector).first

        if item.count():
            full_text = clean_text(item.inner_text())

            if full_text:
                break

    return {
        "law_id": (
            law_id_match.group(1)
            if law_id_match
            else None
        ),
        "url": page.url,
        "title": title,
        "approval_date": metadata[
            "approval_date"
        ],
        "approval_reference": metadata[
            "approval_reference"
        ],
        "full_text": full_text,
    }


def search_keyword(
    page,
    keyword,
    references,
    max_pages,
):
    """
    اجرای جست‌وجو و بررسی همه صفحات.

    مقدار max_pages برابر صفر یعنی:
    همه صفحات تا آخر بررسی شوند.
    """

    page.goto(
        SEARCH_URL,
        wait_until="domcontentloaded",
        timeout=REQUEST_TIMEOUT,
    )

    wait_for_real_site(page)

    # وارد کردن کلمه در فیلد جست‌وجو
    find_search_input(page).fill(keyword)

    # اعمال فیلتر مرجع تصویب
    apply_reference_filter(
        page,
        references,
    )

    # اجرای جست‌وجو
    click_search(page)

    page.wait_for_load_state(
        "domcontentloaded",
        timeout=REQUEST_TIMEOUT,
    )

    page.wait_for_timeout(1500)

    urls = []
    visited_pages = set()
    page_number = 0

    # حرکت تا انتهای صفحات نتایج
    while True:
        page_number += 1

        # اگر max_pages صفر باشد، محدودیتی وجود ندارد
        if (
            max_pages > 0
            and page_number > max_pages
        ):
            print(
                f"  سقف {max_pages} صفحه رسید."
            )
            break

        if page.url in visited_pages:
            print(
                "  صفحه تکراری بود؛ متوقف شد."
            )
            break

        visited_pages.add(page.url)

        print(
            f"  صفحه نتایج {page_number}: "
            f"{page.url}"
        )

        # جمع‌آوری لینک‌های قوانین
        for url in collect_law_urls(page):
            if url not in urls:
                urls.append(url)

        # رفتن به صفحه بعدی
        if not go_to_next_page(
            page,
            visited_pages,
        ):
            print(
                "  به آخرین صفحه نتایج رسیدیم."
            )
            break

        time.sleep(1)

    return urls


def main():
    """نقطه شروع برنامه."""

    # اصلاح نمایش فارسی در PowerShell ویندوز
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(
            encoding="utf-8"
        )
        sys.stderr.reconfigure(
            encoding="utf-8"
        )

    parser = argparse.ArgumentParser(
        description="کرولر سایت قوانین مجلس"
    )

    parser.add_argument(
        "--keywords",
        nargs="+",
        default=DEFAULT_KEYWORDS,
        help="کلمات مورد جست‌وجو",
    )

    parser.add_argument(
        "--references",
        nargs="*",
        default=[],
        help="یک یا چند مرجع تصویب",
    )

    parser.add_argument(
        "--list-references",
        action="store_true",
        help="نمایش فهرست مراجع تصویب",
    )

    parser.add_argument(
        "--output",
        default=DEFAULT_OUTPUT,
        help="نام فایل خروجی JSON",
    )

    parser.add_argument(
        "--max-pages",
        type=int,
        default=0,
        help=(
            "حداکثر صفحات؛ "
            "عدد صفر یعنی همه صفحات"
        ),
    )

    parser.add_argument(
        "--headless",
        action="store_true",
        help="اجرای بدون نمایش Chrome",
    )

    parser.add_argument(
        "--keep-open",
        action="store_true",
        help="باز ماندن Chrome بعد از پایان",
    )

    args = parser.parse_args()

    with sync_playwright() as playwright:
        # اجرای Chrome واقعی و قابل مشاهده
        browser = playwright.chromium.launch(
            headless=args.headless,
            channel="chrome",
            slow_mo=250
            if not args.headless
            else 0,
        )

        page = browser.new_page(
            locale="fa-IR",
            viewport={
                "width": 1440,
                "height": 1000,
            },
        )

        page.set_default_timeout(
            REQUEST_TIMEOUT
        )

        # فقط نمایش فهرست مراجع
        if args.list_references:
            page.goto(
                SEARCH_URL,
                wait_until="domcontentloaded",
                timeout=REQUEST_TIMEOUT,
            )

            wait_for_real_site(page)

            print("\nفهرست مراجع تصویب:\n")

            references = get_reference_options(page)

            for index, option in enumerate(
                references,
                1,
            ):
                print(
                    f"{index}. "
                    f"{option['label']} "
                    f"[value={option['value']}]"
                )

            if (
                args.keep_open
                and not args.headless
            ):
                input(
                    "\nبرای بستن مرورگر "
                    "Enter بزنید: "
                )

            browser.close()
            return

        # ساختار فایل خروجی
        data = {
            "crawler_info": {
                "source": BASE_URL,
                "keywords_searched": args.keywords,
                "references_filter": args.references,
                "max_pages": (
                    "all"
                    if args.max_pages == 0
                    else args.max_pages
                ),
                "timestamp": (
                    datetime.now()
                    .astimezone()
                    .isoformat()
                ),
            },
            "results": [],
        }

        # لینک‌های یکتا برای همه کلمات
        all_urls = []

        for keyword in args.keywords:
            print(
                f"\nجست‌وجو برای: {keyword}"
            )

            urls = search_keyword(
                page=page,
                keyword=keyword,
                references=args.references,
                max_pages=args.max_pages,
            )

            for url in urls:
                if url not in all_urls:
                    all_urls.append(url)

        print(
            f"\nتعداد قوانین یکتا: "
            f"{len(all_urls)}"
        )

        # باز کردن و استخراج تک‌تک قوانین
        for index, url in enumerate(
            all_urls,
            1,
        ):
            print(
                f"[{index}/{len(all_urls)}] "
                f"دریافت: {url}"
            )

            try:
                law = extract_law(
                    page,
                    url,
                )

                data["results"].append(law)

            except Exception as error:
                print(
                    f"خطا در دریافت {url}: "
                    f"{error}"
                )

        # ذخیره JSON
        output_path = Path(args.output)

        output_path.write_text(
            json.dumps(
                data,
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

        print(
            f"\nخروجی ذخیره شد:\n"
            f"{output_path.resolve()}"
        )

        if (
            args.keep_open
            and not args.headless
        ):
            input(
                "\nبرای بستن مرورگر "
                "Enter بزنید: "
            )

        browser.close()


if __name__ == "__main__":
    main()
