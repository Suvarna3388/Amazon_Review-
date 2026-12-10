# Amazon v1
"""
Amazon login (never bypasses security controls).

Amazon only shows the full, paged review list to a signed-in customer, so the scraper signs in first.
The signed-in session is kept in the dedicated Chrome profile, so a later run normally finds it still valid
("saved_session") and does not need to log in again.

Flow: open the marketplace home page -> already signed in? done. Otherwise follow the "Sign in" link, then
look at what Amazon ACTUALLY shows and react to it:
  * email / mobile field -> type AMZ_LOGIN_ID, press Continue
  * password field       -> type AMZ_PASSWORD (tick "Keep me signed in"), press Sign in
  * OTP / verification   -> read the fresh Amazon e-mail over Gmail IMAP (AMZ_EMAIL / AMZ_APP_PASSWORD) and
                            type the code; with no Gmail access, wait for you to type it in a visible browser
  * CAPTCHA / puzzle     -> pause and wait for you in a visible browser; nothing is solved or bypassed
Success is reported only after Amazon's header shows a signed-in account.

Passwords and OTPs are never logged or written to reports.
"""
import email
import imaplib
import logging
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr, parsedate_to_datetime

from az_common import env

log = logging.getLogger("az")

LOGGED_IN, FAILED, NOT_CONFIGURED, DISABLED = "logged_in", "failed", "not_configured", "disabled"
S_EMAIL, S_PASSWORD, S_OTP, S_CAPTCHA, S_ERROR, S_CONTINUE, S_DONE, S_OTHER = (
    "email", "password", "otp", "captcha", "error", "continue", "done", "other")

_PLACEHOLDER = re.compile(r"^(your[_\- ]|new[_\- ]|change[_\- ]?me|example|xxx)", re.I)


def _real(value):
    return None if not value or _PLACEHOLDER.match(value.strip()) else value.strip()


# --------------------------------------------------------------------------- #
# credentials, masking, redaction
# --------------------------------------------------------------------------- #
@dataclass
class Credentials:
    login_id: str = None        # Amazon e-mail or mobile number
    gmail_user: str = None      # inbox that receives Amazon's verification e-mails
    gmail_app_password: str = field(default=None, repr=False)
    password: str = field(default=None, repr=False)

    def secrets(self):
        return [v for v in (self.gmail_app_password, self.password) if v]

    @property
    def gmail_ready(self):
        return bool(self.gmail_user and self.gmail_app_password)


def is_phone(value):
    digits = re.sub(r"[\s+\-()]", "", value or "")
    return digits.isdigit() and 10 <= len(digits) <= 15


def load_credentials():
    login_id = _real(env("AMZ_LOGIN_ID"))
    gmail_user = _real(env("AMZ_EMAIL"))
    if not login_id and gmail_user:
        login_id = gmail_user
    if login_id and "@" not in login_id and not is_phone(login_id):
        raise ValueError("AMZ_LOGIN_ID must be an email address or phone number")
    app_pass = _real(env("AMZ_APP_PASSWORD"))
    if not gmail_user and login_id and "@" in login_id:
        gmail_user = login_id
    return Credentials(login_id=login_id, gmail_user=gmail_user,
                       gmail_app_password=app_pass.replace(" ", "") if app_pass else None,
                       password=_real(env("AMZ_PASSWORD")))


def mask_identifier(value):
    v = (value or "").strip()
    if not v:
        return ""
    if "@" in v:
        name, _, domain = v.partition("@")
        return f"{name[:2]}***@{domain}"
    return f"{v[:2]}{'*' * max(len(v) - 4, 2)}{v[-2:]}"


def redact(text, secrets):
    out = str(text)
    for s in secrets or []:
        if s:
            out = out.replace(s, "***")
    return out


@dataclass
class LoginResult:
    status: str = FAILED
    method: str = "none"            # saved_session | password | password_otp_gmail | password_otp_manual | none
    reason: str = ""
    state: str = ""
    final_url: str = ""
    login_id_masked: str = ""
    manual_steps: list = field(default_factory=list)

    @property
    def logged_in(self):
        return self.status == LOGGED_IN

    def as_dict(self):
        d = asdict(self)
        d["logged_in"] = self.logged_in
        return d


# --------------------------------------------------------------------------- #
# page-state classification (pure, offline-testable)
# --------------------------------------------------------------------------- #
_CAPTCHA_TEXT = ("enter the characters you see", "type the characters you see", "solve this puzzle",
                 "not a robot", "captcha", "verify you are human", "unusual activity")
_ERROR_TEXT = ("incorrect phone number or password", "your password is incorrect", "we cannot find an account",
               "no account found", "there was a problem", "invalid otp", "incorrect otp", "wrong code",
               "the code you entered is not valid", "account is locked", "temporarily locked",
               "too many attempts", "cannot find an account with that email")


def classify_login_state(url, text, flags):
    """flags: dict of booleans {'email','password','otp','captcha_box','error_box','continue_btn','signed_in'}
    describing which controls are visible. Returns one of the S_* constants."""
    low = (text or "").lower()
    if flags.get("signed_in"):
        return S_DONE
    if flags.get("captcha_box") or any(p in low for p in _CAPTCHA_TEXT):
        return S_CAPTCHA
    if flags.get("error_box") and any(p in low for p in _ERROR_TEXT):
        return S_ERROR
    if flags.get("otp"):
        return S_OTP
    if flags.get("password"):
        return S_PASSWORD
    if flags.get("email"):
        return S_EMAIL
    if flags.get("continue_btn") and ("/ap/cvf" in (url or "") or "verif" in low or "one time password" in low):
        return S_CONTINUE
    return S_OTHER


def error_reason(text):
    low = (text or "").lower()
    for p in _ERROR_TEXT:
        if p in low:
            return p
    return "Amazon reported a sign-in problem"


# --------------------------------------------------------------------------- #
# OTP from Gmail (read-only IMAP)
# --------------------------------------------------------------------------- #
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_OTP_WORDS = ("otp", "one time password", "one-time password", "verification code", "security code",
              "verify your identity", "sign-in attempt", "sign in attempt", "code")


@dataclass
class OtpResult:
    otp: str = None
    reason: str = ""


def _message_text(msg):
    parts = [str(msg.get("subject", ""))]
    for part in (msg.walk() if msg.is_multipart() else [msg]):
        ctype = part.get_content_type()
        if ctype not in ("text/plain", "text/html"):
            continue
        payload = part.get_payload(decode=True)
        if not payload:
            continue
        raw = payload.decode(part.get_content_charset() or "utf-8", errors="ignore")
        if ctype == "text/html":
            from bs4 import BeautifulSoup
            raw = BeautifulSoup(raw, "html.parser").get_text(" ")
        parts.append(raw)
    return " ".join(parts)


def sender_allowed(from_header, domains):
    addr = parseaddr(from_header or "")[1].lower()
    domain = addr.rpartition("@")[2]
    return bool(domain) and any(domain == d or domain.endswith("." + d) for d in domains)


def message_sent_at(msg):
    try:
        sent = parsedate_to_datetime(msg["Date"])
        return sent if sent.tzinfo else sent.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def extract_otp(msg, since, domains=("amazon.in", "amazon.com"), skew=timedelta(seconds=60)):
    """6-digit code from one Amazon message, or None. Checks sender domain, send time (unparseable or
    stale dates are rejected) and that the text really carries a verification code."""
    if not sender_allowed(msg.get("From"), domains):
        return None
    sent = message_sent_at(msg)
    if sent is None or sent < since - skew:
        return None
    text = _message_text(msg)
    if not any(w in text.lower() for w in _OTP_WORDS):
        return None
    m = re.search(r"(?:otp|one[- ]time password|verification code|security code|code)\D{0,40}?\b(\d{6})\b", text, re.I)
    if m:
        return m.group(1)
    nums = set(re.findall(r"\b(\d{6})\b", text))
    return nums.pop() if len(nums) == 1 else None


class Clock:
    def now(self):
        return time.monotonic()

    def sleep(self, seconds):
        time.sleep(seconds)

    def utcnow(self):
        return datetime.now(timezone.utc)


def wait_until(fn, timeout, interval, clock):
    end = clock.now() + timeout
    while True:
        value = fn()
        if value or clock.now() >= end:
            return value
        clock.sleep(interval)


def fetch_otp_from_gmail(user, app_password, since, timeout=90, interval=5,
                         domains=("amazon.in", "amazon.com"), imap_factory=imaplib.IMAP4_SSL, clock=None):
    """Poll Gmail (read-only) for an Amazon verification e-mail sent after `since`."""
    clock = clock or Clock()
    state = {"reason": "no matching Amazon verification e-mail arrived in time"}

    def attempt():
        mail = None
        try:
            mail = imap_factory("imap.gmail.com")
            mail.login(user, app_password)
            mail.select("INBOX", readonly=True)
            d = since - timedelta(days=1)
            day = f"{d.day:02d}-{_MONTHS[d.month - 1]}-{d.year}"
            _, data = mail.search(None, f'(FROM "amazon" SINCE {day})')
            ids = data[0].split()[-15:] if data and data[0] else []
            found = []
            for mid in reversed(ids):
                _, msg_data = mail.fetch(mid, "(RFC822)")
                msg = email.message_from_bytes(msg_data[0][1])
                otp = extract_otp(msg, since, domains)
                if otp:
                    found.append((message_sent_at(msg), otp))
            if found:
                return max(found, key=lambda x: x[0])[1]
        except imaplib.IMAP4.error:
            state["reason"] = "Gmail rejected the login (check AMZ_EMAIL / AMZ_APP_PASSWORD and that IMAP is enabled)"
            state["fatal"] = True
            return None
        except Exception as exc:
            state["reason"] = f"Gmail connection problem ({type(exc).__name__})"
        finally:
            try:
                if mail:
                    mail.logout()
            except Exception:
                pass
        return None

    otp = wait_until(lambda: attempt() or state.get("fatal"), timeout, interval, clock)
    if otp and otp is not True:
        return OtpResult(otp=otp)
    return OtpResult(reason=state["reason"])


# --------------------------------------------------------------------------- #
# Live Selenium implementation
# --------------------------------------------------------------------------- #
_SEL = {
    "email": "#ap_email, input[name='email'], #ap_email_login",
    "password": "#ap_password, input[name='password']",
    "otp": "input[name='otpCode'], #auth-mfa-otpcode, #cvf-input-code, input[name='code'], input[autocomplete='one-time-code']",
    "captcha": "#auth-captcha-guess, input[name='cvf_captcha_input'], #captchacharacters, input[name='cvf_captcha_captcha_token']",
    "error": "#auth-error-message-box, #auth-warning-message-box, .a-alert-error, #cvf-input-code-error, .a-alert-warning",
    "continue_btn": "#continue, input#continue, #cvf-submit-otp-button input, #cvf-submit-otp-button, #auth-send-code, input[type='submit']",
    "submit_email": "#continue, input#continue, span#continue input, input[type='submit']",
    "submit_password": "#signInSubmit, input#signInSubmit",
    "submit_otp": "#auth-signin-button, #cvf-submit-otp-button input, #cvf-submit-otp-button, input[type='submit'], #a-autoid-0 input",
    "remember": "input[name='rememberMe']",
    "nav_account": "#nav-link-accountList-nav-line-1, #nav-link-accountList",
    "nav_signin_link": "#nav-link-accountList",
}


class LiveLogin:
    def __init__(self, driver):
        self.d = driver

    def _visible(self, css):
        from selenium.webdriver.common.by import By
        try:
            return [e for e in self.d.find_elements(By.CSS_SELECTOR, css) if e.is_displayed()]
        except Exception:
            return []

    def text(self):
        try:
            return self.d.execute_script("return document.body ? document.body.innerText : ''") or ""
        except Exception:
            return ""

    def signed_in(self):
        """Header greeting shows a name instead of 'Hello, sign in'."""
        for el in self._visible("#nav-link-accountList-nav-line-1"):
            t = (el.text or el.get_attribute("textContent") or "").strip().lower()
            if t:
                return "sign in" not in t and "sign-in" not in t
        return False

    def flags(self):
        v = self._visible
        return {"email": bool(v(_SEL["email"])) and not v(_SEL["password"]), "password": bool(v(_SEL["password"])),
                "otp": bool(v(_SEL["otp"])), "captcha_box": bool(v(_SEL["captcha"])),
                "error_box": bool(v(_SEL["error"])), "continue_btn": bool(v(_SEL["continue_btn"])),
                "signed_in": self.signed_in()}

    def state(self):
        return classify_login_state(self.d.current_url, self.text(), self.flags())

    _POPUP_JS = """
const words = arguments[0];
const roots = document.querySelectorAll('[role="dialog"], [aria-modal="true"], .a-popover, .a-modal-scroller, .a-popover-modal');
for (const root of roots) {
  const r = root.getBoundingClientRect();
  if (!(r.width > 0 && r.height > 0)) continue;
  for (const b of root.querySelectorAll('button, a, input[type="button"], input[type="submit"], span[role="button"]')) {
    const t = ((b.innerText || b.value || b.getAttribute('aria-label') || '')).trim().toLowerCase();
    if (words.includes(t)) { b.click(); return t; }
  }
}
return '';
"""

    def dismiss_popups(self):
        """Press Cancel / Not now on an in-page popup. Native Windows or Chrome dialogs are prevented elsewhere
        (az_browser.install_passkey_block). Returns the label that was clicked, or ''."""
        try:
            return self.d.execute_script(self._POPUP_JS, ["cancel", "not now", "no thanks", "skip", "maybe later"]) or ""
        except Exception:
            return ""

    def type_into(self, css, value):
        els = self._visible(css)
        if not els:
            return False
        el = els[0]
        try:
            el.clear()
        except Exception:
            pass
        el.send_keys(value)
        return True

    def click(self, css):
        els = self._visible(css)
        if not els:
            return False
        try:
            els[0].click()
        except Exception:
            self.d.execute_script("arguments[0].click();", els[0])
        return True


def _home(host):
    return f"https://{host}/"


def _open_signin(page, host):
    from selenium.webdriver.common.by import By
    page.d.get(_home(host))
    time.sleep(2)
    if page.signed_in():
        return True
    try:
        link = page.d.find_element(By.CSS_SELECTOR, _SEL["nav_signin_link"])
        href = link.get_attribute("href")
        if href and "/ap/signin" in href:
            page.d.get(href)
        else:
            link.click()
    except Exception:
        page.d.get(f"https://{host}/ap/signin")
    return False


def run_login(page, creds, settings, host, clock=None, fetch_otp=fetch_otp_from_gmail, interactive=None):
    """Drive the sign-in screens. `page` is a LiveLogin (or any object with the same methods)."""
    clock = clock or Clock()
    interactive = (not settings.get("headless")) if interactive is None else interactive
    res = LoginResult(login_id_masked=mask_identifier(creds.login_id))
    secrets = creds.secrets()
    step_timeout = float(settings.get("login_step_timeout_seconds", 30))
    manual_timeout = float(settings.get("login_manual_wait_seconds", 240))
    gmail_wait = float(settings.get("login_gmail_wait_seconds", 90))
    domains = tuple(settings.get("otp_sender_domains") or ("amazon.in", "amazon.com"))

    if _open_signin(page, host):
        res.status, res.method, res.state, res.final_url = LOGGED_IN, "saved_session", S_DONE, page.d.current_url.split("?")[0]
        return res
    if not creds.login_id:
        res.status, res.reason = NOT_CONFIGURED, "AMZ_LOGIN_ID is not configured and the saved session is not signed in"
        return res

    done = {S_EMAIL: False, S_PASSWORD: False, S_OTP: 0, S_CONTINUE: 0}
    used_otp_gmail = used_manual = False
    deadline = clock.now() + 4 * step_timeout + manual_timeout + gmail_wait
    otp_since = None
    dismiss = getattr(page, "dismiss_popups", None)
    while clock.now() < deadline:
        if dismiss:
            clicked = dismiss()
            if clicked:
                log.info("Closed a sign-in popup (%s)", clicked)
        st = page.state()
        res.state = st
        if st == S_DONE:
            res.status, res.final_url = LOGGED_IN, page.d.current_url.split("?")[0]
            res.method = ("password_otp_gmail" if used_otp_gmail else "password_otp_manual" if used_manual else "password")
            return res
        if st == S_ERROR:
            res.status, res.reason = FAILED, redact(f"Amazon reported: {error_reason(page.text())}", secrets)
            return res
        if st == S_CAPTCHA:
            if not interactive:
                res.status, res.reason = FAILED, "Amazon asked for a CAPTCHA / security check; run once with --show-browser and solve it"
                res.manual_steps.append("captcha")
                return res
            res.manual_steps.append("captcha")
            log.warning("Amazon shows a security check - please solve it in the open browser window")
            if not wait_until(lambda: page.state() != S_CAPTCHA, manual_timeout, 2, clock):
                res.status, res.reason = FAILED, "timed out waiting for the security check to be completed"
                return res
            continue
        if st == S_EMAIL and not done[S_EMAIL]:
            done[S_EMAIL] = True
            page.type_into(_SEL["email"], creds.login_id)
            page.click(_SEL["submit_email"])
        elif st == S_PASSWORD and not done[S_PASSWORD]:
            if not creds.password:
                if not interactive:
                    res.status, res.reason = FAILED, "AMZ_PASSWORD is not configured"
                    return res
                res.manual_steps.append("password")
                log.warning("Type your Amazon password in the open browser window")
                wait_until(lambda: page.state() != S_PASSWORD, manual_timeout, 2, clock)
                used_manual = True
                done[S_PASSWORD] = True
                continue
            done[S_PASSWORD] = True
            page.type_into(_SEL["password"], creds.password)
            try:
                els = page._visible(_SEL["remember"])
                if els and not els[0].is_selected():
                    els[0].click()
            except Exception:
                pass
            page.click(_SEL["submit_password"])
        elif st == S_OTP and done[S_OTP] < 2:
            done[S_OTP] += 1
            otp_since = otp_since or (clock.utcnow() - timedelta(seconds=90))
            code = None
            if creds.gmail_ready:
                got = fetch_otp(creds.gmail_user, creds.gmail_app_password, otp_since, timeout=gmail_wait,
                                domains=domains)
                code = got.otp
                if not code:
                    res.reason = redact(got.reason, secrets)
            if code:
                used_otp_gmail = True
                page.type_into(_SEL["otp"], code)
                page.click(_SEL["submit_otp"])
            elif interactive:
                used_manual = True
                res.manual_steps.append("otp")
                log.warning("Type the Amazon verification code in the open browser window")
                wait_until(lambda: page.state() != S_OTP, manual_timeout, 2, clock)
            else:
                res.status = FAILED
                res.reason = res.reason or "Amazon asked for a verification code and Gmail access is not configured"
                return res
        elif st == S_CONTINUE and done[S_CONTINUE] < 2:
            done[S_CONTINUE] += 1
            otp_since = clock.utcnow() - timedelta(seconds=30)    # a "send code" press triggers the e-mail
            page.click(_SEL["continue_btn"])
        elif st in (S_EMAIL, S_PASSWORD, S_OTP, S_CONTINUE):
            clock.sleep(2)                    # already acted on this screen: give Amazon time to move on
            if clock.now() + 1 >= deadline:
                break
        else:
            clock.sleep(2)
        clock.sleep(1.5)
    res.status = FAILED
    res.reason = res.reason or f"sign-in did not complete (last screen: {res.state or 'unknown'})"
    return res


def login_to_amazon(driver, settings, host="www.amazon.in", creds=None, clock=None):
    """Sign in (or confirm the saved session). Returns LoginResult; never raises."""
    try:
        creds = creds or load_credentials()
    except ValueError as exc:
        return LoginResult(status=FAILED, reason=str(exc))
    try:
        return run_login(LiveLogin(driver), creds, settings, host, clock=clock)
    except Exception as exc:
        return LoginResult(status=FAILED, reason=redact(f"unexpected error ({type(exc).__name__})", creds.secrets()),
                           login_id_masked=mask_identifier(creds.login_id))
