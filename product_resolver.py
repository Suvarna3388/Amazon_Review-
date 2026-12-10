"""Resolve a product directly from its Amazon listing URL (product title + final ASIN URL)."""
import re

from az_parsing import classify_page
from request_flow import validate_product_url


class ProductResolutionError(ValueError):
    pass


class ProductNotFoundError(ProductResolutionError):
    pass


def clean_title(raw, max_len=100):
    """Product name for the report: collapse spaces, drop Amazon site prefixes/suffixes, cut at a word boundary."""
    t = " ".join((raw or "").split())
    had_prefix = bool(re.match(r"^\s*Amazon\.[a-z.]+\s*:", t, re.I))
    t = re.sub(r"^\s*Amazon\.[a-z.]+\s*:\s*(?:Buy\s+)?", "", t, flags=re.I)
    if had_prefix:                      # "Amazon.in: <product> : Electronics" - drop the trailing category
        t = re.sub(r"\s+:\s*[^:]{1,40}$", "", t)
    t = re.sub(r"\s*:\s*Amazon\.[a-z.]+(?:\s*:.*)?$", "", t, flags=re.I)
    t = re.sub(r"\s*[-|]\s*Amazon\.[a-z.]+\s*$", "", t, flags=re.I)
    t = t.strip(" :-")
    if len(t) > max_len:
        t = t[:max_len].rsplit(" ", 1)[0].rstrip(" ,:;-|")
    return t


def resolve_product(driver, product_url, timeout=20):
    """Open the supplied product URL; return (product name, final product URL)."""
    from selenium.common.exceptions import WebDriverException
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait
    product_url = validate_product_url(product_url)
    if not product_url:
        raise ProductNotFoundError("An Amazon product URL is required")
    driver.get(product_url)
    WebDriverWait(driver, timeout).until(lambda d: d.execute_script("return document.readyState") == "complete")
    try:
        body = driver.execute_script("return document.body ? document.body.innerText.slice(0, 3000) : ''") or ""
    except WebDriverException:
        body = ""
    state, reason = classify_page(driver.current_url, driver.title, body, 0)
    if state == "blocked":
        raise ProductResolutionError(f"Amazon blocked the product page: {reason}")
    try:
        final_url = validate_product_url(driver.current_url)
    except ValueError:
        raise ProductResolutionError("Amazon redirected the supplied URL to a non-product page") from None
    title = ""
    try:
        els = driver.find_elements(By.CSS_SELECTOR, "#productTitle")
        title = clean_title(els[0].text or els[0].get_attribute("textContent")) if els else ""
    except WebDriverException:
        pass
    title = title or clean_title(driver.title)
    if not title or title.lower() in ("page not found", "amazon.in", "amazon.com", "robot check"):
        # DEBUG: show exactly what Chrome landed on (visible in the GitHub Actions log and the sheet's Status Details).
        try:
            snippet = " ".join((driver.execute_script("return document.body ? document.body.innerText : ''") or "").split())[:300]
        except Exception:
            snippet = ""
        import logging
        logging.getLogger(__name__).error("Product page debug | url=%s | title=%r | body=%r", driver.current_url, driver.title, snippet)
        try:
            from pathlib import Path
            d = Path("diagnostics"); d.mkdir(exist_ok=True)
            driver.save_screenshot(str(d / "product_page_debug.png"))
        except Exception:
            pass
        raise ProductNotFoundError(
            "Could not read the product title. Chrome landed on title=%r, text=%r" % (driver.title[:60], snippet[:120]))
    return title, final_url
