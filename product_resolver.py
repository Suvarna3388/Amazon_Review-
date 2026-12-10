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


def _dismiss_continue_shopping(driver, attempts=3):
    """Amazon sometimes shows 'Click the button below to continue shopping' instead of the product page
    (a soft bot check). Click the button and wait for the real page; True if a click was made."""
    import logging
    import time
    from selenium.common.exceptions import WebDriverException
    from selenium.webdriver.common.by import By
    xpath = ("//button[contains(normalize-space(.),'Continue shopping')]"
             "|//input[contains(@value,'Continue shopping')]"
             "|//a[contains(normalize-space(.),'Continue shopping')]")
    clicked = False
    for n in range(1, attempts + 1):
        try:
            if driver.find_elements(By.CSS_SELECTOR, "#productTitle"):
                break
            els = [e for e in driver.find_elements(By.XPATH, xpath) if e.is_displayed()]
            if not els:
                break
            logging.getLogger(__name__).warning("Amazon 'Continue shopping' page shown - clicking it (try %d/%d)", n, attempts)
            try:
                els[0].click()
            except WebDriverException:
                driver.execute_script("arguments[0].click();", els[0])
            clicked = True
            time.sleep(4)
        except WebDriverException:
            break
    return clicked


def resolve_product(driver, product_url, timeout=20):
    """Open the supplied product URL; return (product name, final product URL)."""
    from selenium.common.exceptions import WebDriverException
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait
    product_url = validate_product_url(product_url)
    if not product_url:
        raise ProductNotFoundError("An Amazon product URL is required")
    import logging
    # Amazon may first show a 'Continue shopping' page; after clicking it, it can drop us on the home page.
    # Open the product link again (the browser is accepted by then), up to 3 times.
    for load in range(1, 4):
        driver.get(product_url)
        WebDriverWait(driver, timeout).until(lambda d: d.execute_script("return document.readyState") == "complete")
        if _dismiss_continue_shopping(driver):
            WebDriverWait(driver, timeout).until(lambda d: d.execute_script("return document.readyState") == "complete")
        try:
            validate_product_url(driver.current_url)
            break                                   # we are on a product page
        except ValueError:
            logging.getLogger(__name__).warning("Not on the product page after load %d/3 (now at %s) - opening the product link again",
                                                load, driver.current_url)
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
