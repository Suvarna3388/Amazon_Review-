# Amazon v1
"""Selenium layer: Edge driver and a small page adapter. az_collect.py talks to the adapter only
(open / snapshot), so the whole collection pipeline can be tested offline with a fake page."""
import logging
import os
import re
import time
from datetime import datetime
from pathlib import Path

from selenium import webdriver
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.chrome.service import Service as ChromeService
from selenium.common.exceptions import (ElementClickInterceptedException, ElementNotInteractableException,
                                        StaleElementReferenceException, WebDriverException)
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.edge.options import Options as EdgeOptions
from selenium.webdriver.edge.service import Service as EdgeService
from selenium.webdriver.support.ui import WebDriverWait

log = logging.getLogger("az")
ARM_LINUX = os.uname().sysname == "Linux" and os.uname().machine in ("aarch64", "arm64") if hasattr(os, "uname") else False


# Amazon offers "Sign in with a passkey" on the password page. That opens a Windows Security fingerprint dialog and
# then a browser password manager dialog. Both are native windows that Selenium cannot click, so the page is
# told, before any of its own scripts run, that passkeys are unavailable. Amazon then simply shows the password box.
PASSKEY_BLOCK_JS = """
(() => {
  try {
    const deny = () => Promise.reject(new DOMException('The operation is not allowed.', 'NotAllowedError'));
    if (navigator.credentials) {
      const get = navigator.credentials.get.bind(navigator.credentials);
      const create = navigator.credentials.create.bind(navigator.credentials);
      navigator.credentials.get = (o) => (o && o.publicKey) ? deny() : get(o);
      navigator.credentials.create = (o) => (o && o.publicKey) ? deny() : create(o);
    }
    if (window.PublicKeyCredential) {
      PublicKeyCredential.isUserVerifyingPlatformAuthenticatorAvailable = () => Promise.resolve(false);
      PublicKeyCredential.isConditionalMediationAvailable = () => Promise.resolve(false);
    }
  } catch (e) {}
})();
"""


def install_passkey_block(driver):
    """Run PASSKEY_BLOCK_JS on every new page. Returns True when installed (never raises)."""
    try:
        driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {"source": PASSKEY_BLOCK_JS})
        return True
    except Exception:
        return False


def make_driver(headless=False, profile_dir=None, block_images=False):
    opts = ChromeOptions() if ARM_LINUX else EdgeOptions()
    if headless:
        opts.add_argument("--headless=new")
    if profile_dir:
        profile_path = Path(profile_dir)
        if not profile_path.is_absolute():
            profile_path = Path(__file__).resolve().parent / profile_path
        profile_path.mkdir(parents=True, exist_ok=True)
        opts.add_argument(f"--user-data-dir={profile_path}")
    opts.add_argument("--window-size=1400,1000")
    opts.add_argument("--disable-notifications")
    opts.add_argument("--lang=en-IN")
    prefs = {"credentials_enable_service": False,            # no "save password" / Password Manager bubbles
             "profile.password_manager_enabled": False,
             # Always set explicitly: the saved profile remembers the last value, so a profile used once by a
             # headless run (images blocked) would otherwise keep hiding images in a visible window too.
             "profile.managed_default_content_settings.images": 2 if block_images else 1}
    opts.add_experimental_option("prefs", prefs)
    opts.add_argument("--disable-features=WebAuthenticationConditionalUI")

    edge_driver = os.environ.get(
        "EDGEDRIVER_PATH",
        r"C:\actions-runner-amazon\edgedriver\msedgedriver.exe",
    )
    if ARM_LINUX:
        path = os.environ.get("CHROMEDRIVER_PATH", "/snap/bin/chromium.chromedriver")
        drv = webdriver.Chrome(service=ChromeService(executable_path=path), options=opts)
    elif os.path.isfile(edge_driver):
        drv = webdriver.Edge(service=EdgeService(executable_path=edge_driver), options=opts)
    else:
        drv = webdriver.Edge(options=opts)

    install_passkey_block(drv)
    drv.set_page_load_timeout(60)
    drv.set_script_timeout(30)
    try:
        drv.command_executor.set_timeout(90)
    except Exception:
        pass
    return drv


def page_text(driver):
    try:
        return driver.execute_script("return document.body ? document.body.innerText : ''") or ""
    except WebDriverException:
        return ""


def wait_for_content(driver, timeout=25, min_chars=150):
    try:
        WebDriverWait(driver, timeout).until(
            lambda d: d.execute_script("return document.readyState") == "complete" and len(page_text(d)) > min_chars)
        return True
    except Exception:
        return False


def dump_diagnostics(driver, diag_dir, tag):
    """Save HTML + screenshot so a changed layout can be fixed quickly."""
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe = re.sub(r"[^A-Za-z0-9_-]+", "_", tag)[:40]
    base = Path(diag_dir) / f"{safe}_{stamp}"
    try:
        base.with_suffix(".html").write_text(driver.page_source, encoding="utf-8")
        driver.save_screenshot(str(base.with_suffix(".png")))
        log.info("Diagnostics saved: %s.[html|png]", base.name)
        return str(base)
    except Exception as exc:
        log.warning("Could not save diagnostics: %s", exc)
        return None


_LOWER = "translate(normalize-space(.), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz')"

# text fallback when Amazon renames the data-hook: "See more reviews" / "See all reviews" / "See all 3,284 reviews"
SEE_ALL_XPATH = (f"//a[contains({_LOWER}, 'see more reviews') or contains({_LOWER}, 'see all reviews') "
                 f"or (contains({_LOWER}, 'see all') and contains({_LOWER}, 'review'))]")


def find_see_all_link(driver, selectors):
    """First visible 'See more reviews' link on the current page (CSS selectors from the config, then text)."""
    candidates = []
    for css in (selectors or {}).get("see_all_reviews", []):
        try:
            candidates += driver.find_elements(By.CSS_SELECTOR, css)
        except WebDriverException:
            continue
    if not candidates:
        try:
            candidates = driver.find_elements(By.XPATH, SEE_ALL_XPATH)
        except WebDriverException:
            candidates = []
    for el in candidates:
        try:
            if el.is_displayed():
                return el
        except (StaleElementReferenceException, WebDriverException):
            continue
    return None


def _x_exact(text):
    """Innermost visible-text element whose text is exactly `text` (a dropdown trigger or option)."""
    t = text.replace("'", "")
    return (f"//*[not(self::script or self::style) and normalize-space(.)='{t}' "
            f"and not(.//*[normalize-space(.)='{t}'])]")


def _x_show_more(words):
    """Innermost clickable-looking element whose text contains every word, e.g. 'Show 10 more reviews'."""
    conds = " and ".join(f"contains({_LOWER}, '{w.lower()}')" for w in words)
    return (f"//*[(self::button or self::a or self::span or self::div or self::input) and {conds} "
            f"and string-length(normalize-space(.)) < 40 and not(contains({_LOWER}, 'loading')) and not(.//*[{conds}])]")


def _visible(driver, xpath):
    out = []
    try:
        for el in driver.find_elements(By.XPATH, xpath):
            try:
                if el.is_displayed():
                    out.append(el)
            except (StaleElementReferenceException, WebDriverException):
                continue
    except WebDriverException:
        pass
    return out


def _click(driver, el):
    try:
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", el)
        time.sleep(0.3)
        try:
            el.click()
        except (ElementClickInterceptedException, ElementNotInteractableException):
            driver.execute_script("arguments[0].click();", el)
        return True
    except (StaleElementReferenceException, WebDriverException):
        return False


def review_signature(driver, selectors):
    """(number of review blocks, id of the first one): changes when the list refreshes or grows."""
    css = ((selectors or {}).get("review_block") or ['[data-hook="review"]'])[0]
    try:
        return tuple(driver.execute_script(
            "var r=document.querySelectorAll(arguments[0]);return [r.length, r.length?(r[0].id||''):''];", css))
    except WebDriverException:
        return (0, "")


class LivePage:
    """open(url) -> {'ok', 'final_url', 'title', 'html', 'text', 'reason'}; snapshot(tag) -> diagnostics path."""

    def __init__(self, driver, settings, diag_dir):
        self.driver, self.settings, self.diag_dir = driver, settings, diag_dir
        self.delay = float(settings.get("page_delay_seconds", 2.0) or 0)
        self.wait = float(settings.get("page_wait_seconds", 25))
        self.retries = int(settings.get("retries", 2))

    @property
    def url(self):
        try:
            return self.driver.current_url
        except WebDriverException:
            return ""

    @property
    def title(self):
        try:
            return self.driver.title or ""
        except WebDriverException:
            return ""

    def text(self):
        return page_text(self.driver)

    def open(self, url):
        last = ""
        for attempt in range(1, self.retries + 2):
            try:
                if self.delay:
                    time.sleep(self.delay)
                self.driver.get(url)
                ok = wait_for_content(self.driver, self.wait)
                return {"ok": ok, "final_url": self.url, "title": self.title, "html": self._capture(),
                        "text": self.text(), "reason": "" if ok else "page did not finish loading"}
            except WebDriverException as exc:
                last = f"{type(exc).__name__}: {str(exc)[:120]}"
                log.warning("Load attempt %d failed for %s", attempt, url[:80])
                time.sleep(2 * attempt)
        return {"ok": False, "final_url": self.url, "title": self.title, "html": "", "text": "", "reason": last}

    def _scroll_to_see_all(self, selectors):
        """Scroll down the product page in steps (reviews are lazy-loaded) until the 'See more reviews' link
        is on the page or the bottom is reached. Returns the element or None."""
        pause = float(self.settings.get("scroll_pause_seconds", 0.8) or 0)
        steps = max(int(self.settings.get("max_scroll_steps", 40)), 1)
        at_bottom_checks, last_height = 0, -1
        for _ in range(steps):
            link = find_see_all_link(self.driver, selectors)
            if link is not None:
                return link
            try:
                self.driver.execute_script("window.scrollBy(0, Math.max(window.innerHeight * 0.85, 400));")
                if pause:
                    time.sleep(pause)
                height, pos, view = self.driver.execute_script(
                    "return [document.body.scrollHeight, window.scrollY, window.innerHeight];")
            except WebDriverException:
                return None
            if pos + view >= height - 5 and height == last_height:
                at_bottom_checks += 1                    # bottom reached and nothing new loaded
                if at_bottom_checks >= 2:
                    break
            else:
                at_bottom_checks = 0
            last_height = height
        return find_see_all_link(self.driver, selectors)

    _REVIEWS_TAB_JS = """
const label = arguments[0].toLowerCase(), maxTop = arguments[1];
for (const n of document.querySelectorAll('a, button, [role="tab"]')) {
  if ((n.innerText || '').trim().toLowerCase() !== label) continue;
  const r = n.getBoundingClientRect();
  if (r.width > 0 && r.height > 0 && r.top >= 0 && r.top <= maxTop) return n;
}
return null;
"""

    def _find_reviews_tab(self, selectors, label):
        """The 'Reviews' entry of the sticky header that appears once the product page is scrolled."""
        for css in selectors.get("reviews_tab") or []:
            try:
                for el in self.driver.find_elements(By.CSS_SELECTOR, css):
                    if el.is_displayed():
                        return el
            except WebDriverException:
                pass
        try:
            return self.driver.execute_script(self._REVIEWS_TAB_JS, label, 160)
        except WebDriverException:
            return None

    def _click_reviews_tab(self, selectors):
        """Scroll the product page until the sticky header shows 'Reviews' and click it (it jumps to the reviews
        block). Returns True when clicked, False when it never appeared (the caller keeps scrolling instead)."""
        label = (self.settings.get("ui_labels") or {}).get("reviews_tab", "Reviews")
        pause = float(self.settings.get("scroll_pause_seconds", 0.8) or 0)
        for _ in range(max(int(self.settings.get("max_header_scroll_steps", 12)), 1)):
            tab = self._find_reviews_tab(selectors, label)
            if tab is not None:
                try:
                    try:
                        tab.click()
                    except (ElementClickInterceptedException, ElementNotInteractableException):
                        self.driver.execute_script("arguments[0].click();", tab)
                    time.sleep(max(pause, 1.0))               # let the page jump and the reviews block load
                    return True
                except (StaleElementReferenceException, WebDriverException):
                    return False
            try:
                self.driver.execute_script("window.scrollBy(0, Math.max(window.innerHeight * 0.6, 300));")
                if pause:
                    time.sleep(pause)
            except WebDriverException:
                return False
        return False

    def open_all_reviews(self, product_url, selectors):
        """Human-style route to the reviews: open the product page, scroll to the reviews at the bottom, click
        'See more reviews' and wait for the all-reviews page. Same result shape as open(), plus 'clicked'."""
        nav = self.open(product_url)
        if not nav["ok"]:
            return {**nav, "clicked": False}
        via_tab = bool(self.settings.get("click_reviews_tab", True)) and self._click_reviews_tab(selectors)
        link = self._scroll_to_see_all(selectors)
        if link is None:
            return {**nav, "clicked": False, "reviews_tab_clicked": via_tab,
                    "reason": "'See more reviews' link not found at the bottom of the product page"}
        try:
            self.driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", link)
            time.sleep(0.5)
            try:
                link.click()
            except (ElementClickInterceptedException, ElementNotInteractableException):
                self.driver.execute_script("arguments[0].click();", link)
        except (StaleElementReferenceException, WebDriverException) as exc:
            return {**nav, "clicked": False, "reason": f"could not click 'See more reviews': {type(exc).__name__}"}
        try:                                              # wait until we are on the reviews list
            WebDriverWait(self.driver, self.wait).until(
                lambda d: "/product-reviews/" in d.current_url or "/customer-reviews/" in d.current_url
                or "/ap/signin" in d.current_url or bool(d.find_elements(By.CSS_SELECTOR, '[data-hook="review"], article.arp-review')))
        except Exception:
            pass
        ok = wait_for_content(self.driver, self.wait)
        return {"ok": ok, "final_url": self.url, "title": self.title, "html": self._capture(),
                "text": self.text(), "reason": "" if ok else "reviews page did not finish loading", "clicked": True,
                "reviews_tab_clicked": via_tab}

    # ---- all-reviews page: dropdowns and the 'Show 10 more reviews' button ----
    def _labels(self):
        return self.settings.get("ui_labels") or {}

    _HIDDEN_JS = """
document.querySelectorAll('[data-hook="review"], article.arp-review').forEach(function (b) {
  if (!/translated from/i.test(b.innerText || '')) return;
  b.querySelectorAll('*').forEach(function (e) {
    var cs = getComputedStyle(e);
    if (cs.display === 'none' || cs.visibility === 'hidden') e.setAttribute('data-az-hidden', '1');
  });
});
"""

    def translate_reviews(self):
        """Click every 'Translate review to English' link on the page so the English text is what gets read."""
        label = (self._labels()).get("translate", "Translate review to English")
        stats = getattr(self, "translate_stats", None) or {"clicked": 0, "left": 0}
        self.translate_stats = stats
        for _ in range(3):                                   # translating can re-render; look again
            links = _visible(self.driver, _x_exact(label))
            if not links:
                break
            for el in links:
                try:
                    self.driver.execute_script("arguments[0].click();", el)
                    stats["clicked"] += 1
                except (StaleElementReferenceException, WebDriverException):
                    continue
            end = time.time() + 6
            while time.time() < end and _visible(self.driver, _x_exact(label)):
                time.sleep(0.4)
        stats["left"] = len(_visible(self.driver, _x_exact(label)))
        return stats

    def _capture(self):
        """The page's HTML for the parser: reviews translated to English first, hidden original text marked."""
        if self.settings.get("translate_to_english", True):
            try:
                self.translate_reviews()
                self.driver.execute_script(self._HIDDEN_JS)
            except WebDriverException:
                pass
        return self.driver.page_source

    def clear_filters(self, selectors=None):
        """Scroll to the top and press 'Clear filter' (shown while any filter is active), so every cycle starts clean."""
        label = (self._labels()).get("clear_filter", "Clear filter")
        try:
            self.driver.execute_script("window.scrollTo(0, 0);")
        except WebDriverException:
            pass
        links = _visible(self.driver, _x_exact(label))
        if not links:
            self._section_state = {}
            return False
        before = review_signature(self.driver, selectors or {})
        if not _click(self.driver, links[0]):
            return False
        self._wait_signature_change(before, selectors or {})
        self._section_state = {}
        log.info("Pressed 'Clear filter'")
        return True

    def _wait_signature_change(self, before, selectors):
        end = time.time() + float(self.settings.get("filter_wait_seconds", 10))
        while time.time() < end:
            time.sleep(0.4)
            if review_signature(self.driver, selectors) != before:
                break
        wait_for_content(self.driver, 5)
        time.sleep(0.5)

    def _choose(self, trigger_texts, option_text, selectors):
        """Open the dropdown whose current text is one of trigger_texts and pick option_text."""
        for t in trigger_texts:
            triggers = _visible(self.driver, _x_exact(t))
            if not triggers:
                continue
            before = review_signature(self.driver, selectors)
            if not _click(self.driver, triggers[0]):
                continue
            time.sleep(0.4)
            options = [e for e in _visible(self.driver, _x_exact(option_text)) if e != triggers[0]]
            if not options:
                _click(self.driver, triggers[0])         # close it again
                return False
            if not _click(self.driver, options[-1]):
                return False
            self._wait_signature_change(before, selectors)
            return True
        return False

    def select_review_filters(self, star, sort_by, selectors):
        """Use the page's own dropdowns: Sort by -> 'Most recent', stars -> 'N star only'.
        Returns {'ok', 'html', 'reason'}; ok only when both dropdowns show the wanted choice."""
        L = self._labels()
        recent, top = L.get("sort_recent", "Most recent"), L.get("sort_top", "Top reviews")
        want_sort = recent if sort_by == "recent" else top
        want_star = L.get("star_option", "{n} star only").format(n=star)
        self.clear_filters(selectors)                      # back at the top: start every cycle without filters
        star_texts = [L.get("star_all", "All stars")] + [L.get("star_option", "{n} star only").format(n=n) for n in (5, 4, 3, 2, 1)] \
            + list(L.get("star_extra", []))
        sort_texts = [top, recent]
        for _ in range(3):                                # a change of one dropdown may reset the other: re-check
            have_sort = bool(_visible(self.driver, _x_exact(want_sort)))
            have_star = bool(_visible(self.driver, _x_exact(want_star)))
            if have_sort and have_star:
                return {"ok": True, "html": self._capture(), "reason": ""}
            if not have_star and not self._choose(star_texts, want_star, selectors):
                return {"ok": False, "html": "", "reason": f"could not choose '{want_star}' in the stars dropdown"}
            if not have_sort and not self._choose(sort_texts, want_sort, selectors):
                return {"ok": False, "html": "", "reason": f"could not choose '{want_sort}' in the sort dropdown"}
        return {"ok": False, "html": "", "reason": "dropdown choices did not stay selected"}

    def load_more_reviews(self, selectors):
        """Click 'Show 10 more reviews' once. {'clicked': False} when the button is gone (end of list / cap)."""
        words = self._labels().get("show_more_words", ["show", "more review"])
        buttons = _visible(self.driver, _x_show_more(words))
        if not buttons:
            return {"clicked": False, "html": self._capture(), "reason": "no 'Show more reviews' button"}
        before = review_signature(self.driver, selectors)
        if not _click(self.driver, buttons[-1]):
            return {"clicked": False, "html": self._capture(), "reason": "could not click 'Show more reviews'"}
        end = time.time() + self.wait
        while time.time() < end:
            time.sleep(0.4)
            if review_signature(self.driver, selectors)[0] > before[0]:
                break
        if self.delay:
            time.sleep(self.delay)
        return {"clicked": True, "html": self._capture(), "reason": ""}

    # ---- extra sections: reviewers / variants / image-video dropdowns ----
    _OPTIONS_JS = """
    var t = arguments[0], tr = t.getBoundingClientRect(), out = [], seen = {};
    var POP = '[role=listbox],[role=menu],[class*=popover],[class*=dropdown],[class*=flyout],[class*=menu]';
    var all = document.querySelectorAll('body *'), pop = [];
    for (var i = 0; i < all.length; i++) {
      var e = all[i]; if (e.children.length || t.contains(e)) continue;
      var s = (e.textContent || '').trim().replace(/\\s+/g, ' ');
      if (!s || s.length > 80 || seen[s]) continue;
      var r = e.getBoundingClientRect(); if (r.width <= 0 || r.height <= 0) continue;
      var cs = getComputedStyle(e); if (cs.visibility === 'hidden' || cs.display === 'none') continue;
      if (r.top >= tr.bottom - 2 && r.top <= tr.bottom + 450 && r.left >= tr.left - 40 && r.left <= tr.right + 300) {
        seen[s] = 1; out.push([s, !!e.closest(POP)]);
      }
    }
    var inPop = out.filter(function (x) { return x[1]; }).map(function (x) { return x[0]; });
    return inPop.length ? inPop : out.map(function (x) { return x[0]; });
    """

    def list_section_options(self, kind, selectors=None):
        """Options of the 'reviewers' / 'variants' / 'media' dropdown, without its 'All ...' entry."""
        L = self._labels()
        fixed = (L.get("section_options") or {}).get(kind)
        if fixed:
            return list(fixed)
        all_text = L.get(f"{kind}_all")
        triggers = _visible(self.driver, _x_exact(all_text)) if all_text else []
        if not triggers:
            return []
        if not _click(self.driver, triggers[0]):
            return []
        time.sleep(0.4)
        try:
            found = self.driver.execute_script(self._OPTIONS_JS, triggers[0]) or []
        except WebDriverException:
            found = []
        try:
            self.driver.find_element(By.TAG_NAME, "body").send_keys(Keys.ESCAPE)
        except WebDriverException:
            pass
        time.sleep(0.3)
        return [t for t in found if t != all_text]

    def select_section(self, combo, star, sort_by, selectors):
        """Show star + sort with the given extra sections, e.g. {'variants': 'Colour: Black'}; the other
        dropdowns go back to their 'All ...' entry. Returns {'ok', 'html', 'reason'}."""
        L = self._labels()
        base = self.select_review_filters(star, sort_by, selectors)
        if not base["ok"]:
            return base
        state = getattr(self, "_section_state", {})
        for kind in ("reviewers", "variants", "media"):
            all_text = L.get(f"{kind}_all")
            want = combo.get(kind) or all_text
            if _visible(self.driver, _x_exact(want)):
                state[kind] = want
                continue
            if not all_text or not self._choose([state.get(kind) or all_text, all_text], want, selectors):
                self._section_state = state
                return {"ok": False, "html": "", "reason": f"could not choose '{want}'"}
            state[kind] = want
        self._section_state = state
        return {"ok": True, "html": self._capture(), "reason": ""}

    _SUMMARY_JS = """
const out = {pct: {}, total: null, average: null, text: '', attrs: ''};
try { out.text = (document.body.innerText || '').slice(0, 30000); } catch (e) {}
try {
  out.attrs = Array.from(document.querySelectorAll('[aria-label],[title]'))
    .map(e => (e.getAttribute('aria-label') || '') + ' ' + (e.getAttribute('title') || '')).join('\\n').slice(0, 30000);
} catch (e) {}
for (const e of document.querySelectorAll('body *')) {
  if (e.children.length) continue;
  const t = (e.textContent || '').trim();
  if (out.average === null && /^[1-5]\\.\\d$/.test(t)) out.average = parseFloat(t);
  if (out.total === null && /^\\(\\s*[\\d,]{1,12}\\s*\\)$/.test(t)) out.total = parseInt(t.replace(/[^\\d]/g, ''), 10);
  const m = t.match(/^([1-5])\\s*[- ]?stars?$/i);
  if (m && out.pct[m[1]] === undefined) {
    let a = e;
    for (let i = 0; i < 5 && a; i++) {
      a = a.parentElement;
      if (!a) break;
      const tx = (a.innerText || '').replace(/\\s+/g, ' ').trim();
      const mm = tx.match(/(\\d{1,3})\\s*%/);
      if (mm && tx.length < 80) { out.pct[m[1]] = parseInt(mm[1], 10); break; }
    }
  }
}
return out;
"""

    def read_rating_summary(self):
        """The star histogram as the person sees it: '5 star ... 71%' rows and the '(83)' total next to the
        average. Used when the page's HTML cannot be parsed. Two independent readings are combined: a walk over the
        page elements and a parse of the page's visible text. Waits a few seconds for a late-rendering histogram.
        Returns {'pct': {5: 71, ...}, 'total': 83, 'average': 4.5}."""
        from az_parsing import parse_histogram_text
        best = {}
        for attempt in range(4):
            try:
                d = self.driver.execute_script(self._SUMMARY_JS) or {}
            except WebDriverException:
                return best
            dom = {int(k): int(v) for k, v in (d.get("pct") or {}).items()}
            txt = parse_histogram_text((d.get("text") or "") + "\n" + (d.get("attrs") or ""))
            # the reading that found all five stars wins; the other one fills in a missing total / average
            pct = dom if len(dom) == 5 else (txt["pct"] if len(txt["pct"]) == 5 else (dom if len(dom) >= len(txt["pct"]) else txt["pct"]))
            best = {"pct": pct, "total": d.get("total") or txt["total"], "average": d.get("average") or txt["average"]}
            if len(pct) == 5 and best["total"]:
                break
            time.sleep(1.0)
        return best

    def shown_count(self):
        """Amazon's own '3,358 customer reviews' line for the filters chosen right now (None if not shown)."""
        from az_parsing import parse_shown_count
        return parse_shown_count(page_text(self.driver))

    def snapshot(self, tag):
        return dump_diagnostics(self.driver, self.diag_dir, tag)
