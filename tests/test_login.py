import email.message
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import az_login as L


def msg(frm="Amazon <no-reply@amazon.in>", body="Your Amazon verification code is 123456. Do not share it.",
        when=None, subject="Amazon sign-in attempt"):
    m = email.message.EmailMessage()
    m["From"], m["Subject"] = frm, subject
    m["Date"] = email.utils.format_datetime(when or datetime.now(timezone.utc))
    m.set_content(body)
    return m


SINCE = datetime.now(timezone.utc) - timedelta(minutes=2)


def test_otp_is_extracted_from_a_fresh_amazon_message():
    assert L.extract_otp(msg(), SINCE) == "123456"


def test_otp_rejects_foreign_sender_stale_message_and_non_otp_text():
    assert L.extract_otp(msg(frm="Eve <eve@evil.example>"), SINCE) is None
    assert L.extract_otp(msg(frm="x@amazon.in.evil.example"), SINCE) is None
    assert L.extract_otp(msg(when=datetime.now(timezone.utc) - timedelta(hours=2)), SINCE) is None
    assert L.extract_otp(msg(body="Your order 654321 has shipped", subject="Shipped"), SINCE) is None


def test_state_classification():
    f = lambda **k: {"email": False, "password": False, "otp": False, "captcha_box": False, "error_box": False,
                     "continue_btn": False, "signed_in": False, **k}
    c = L.classify_login_state
    assert c("https://www.amazon.in/ap/signin", "", f(email=True)) == L.S_EMAIL
    assert c("https://www.amazon.in/ap/signin", "", f(password=True)) == L.S_PASSWORD
    assert c("https://www.amazon.in/ap/mfa", "", f(otp=True)) == L.S_OTP
    assert c("https://www.amazon.in/ap/signin", "Enter the characters you see", f(email=True)) == L.S_CAPTCHA
    assert c("https://www.amazon.in/ap/signin", "Your password is incorrect", f(password=True, error_box=True)) == L.S_ERROR
    assert c("https://www.amazon.in/", "", f(signed_in=True)) == L.S_DONE
    assert c("https://www.amazon.in/ap/cvf/request", "Verify", f(continue_btn=True)) == L.S_CONTINUE


def test_masking_and_redaction():
    assert L.mask_identifier("someone@gmail.com") == "so***@gmail.com"
    assert "hunter2" not in L.redact("bad password hunter2", ["hunter2"])


def test_placeholders_in_env_are_ignored(monkeypatch):
    monkeypatch.setenv("AMZ_LOGIN_ID", "your_amazon_email_or_mobile")
    monkeypatch.delenv("AMZ_EMAIL", raising=False)
    assert L.load_credentials().login_id is None


# ---- scripted page: lets run_login be tested without a browser ----------------------------------------------
class Driver:
    def __init__(self):
        self.current_url = "https://www.amazon.in/"

    def get(self, url):
        self.current_url = url


class Clock:
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s

    def utcnow(self):
        return datetime.now(timezone.utc)


class Script:
    """Screens advance when the right control is used: email -> password -> (otp) -> done."""

    def __init__(self, screens, signed_in_at_start=False, error_text=""):
        self.d, self.screens, self.i = Driver(), list(screens), 0
        self.signed = signed_in_at_start
        self.typed, self.clicked, self.error_text = [], [], error_text

    def signed_in(self):
        return self.signed

    def state(self):
        if self.signed:
            return L.S_DONE
        return self.screens[self.i] if self.i < len(self.screens) else L.S_DONE if self.signed else L.S_OTHER

    def text(self):
        return self.error_text

    def _visible(self, css):
        return []

    def type_into(self, css, value):
        self.typed.append(value)
        return True

    def click(self, css):
        self.clicked.append(css)
        self.i += 1
        if self.i >= len(self.screens):
            self.signed = True
        return True


def run(page, creds, **settings):
    s = {"headless": True, "login_step_timeout_seconds": 5, "login_manual_wait_seconds": 5,
         "login_gmail_wait_seconds": 5, **settings}
    L._open_signin = lambda p, host: p.signed_in()
    return L.run_login(page, creds, s, "www.amazon.in", clock=Clock(),
                       fetch_otp=lambda *a, **k: L.OtpResult(otp="654321"))


CREDS = L.Credentials(login_id="me@example.com", password="pw!", gmail_user="me@example.com", gmail_app_password="app")


def test_saved_session_needs_no_login():
    r = run(Script([], signed_in_at_start=True), CREDS)
    assert r.logged_in and r.method == "saved_session"


def test_email_password_login():
    p = Script([L.S_EMAIL, L.S_PASSWORD])
    r = run(p, CREDS)
    assert r.logged_in and r.method == "password" and p.typed == ["me@example.com", "pw!"]


def test_otp_is_read_from_gmail_and_typed():
    p = Script([L.S_EMAIL, L.S_PASSWORD, L.S_OTP])
    r = run(p, CREDS)
    assert r.logged_in and r.method == "password_otp_gmail" and p.typed[-1] == "654321"


def test_otp_without_gmail_in_headless_mode_fails_clearly():
    p = Script([L.S_EMAIL, L.S_PASSWORD, L.S_OTP])
    r = run(p, L.Credentials(login_id="me@example.com", password="pw!"))
    assert not r.logged_in and "Gmail access is not configured" in r.reason


def test_captcha_headless_fails_without_trying_to_bypass():
    p = Script([L.S_EMAIL, L.S_CAPTCHA])
    r = run(p, CREDS)
    assert not r.logged_in and "CAPTCHA" in r.reason and "captcha" in r.manual_steps


def test_wrong_password_is_reported_without_leaking_it():
    p = Script([L.S_EMAIL, L.S_PASSWORD, L.S_ERROR], error_text="Your password is incorrect")
    r = run(p, CREDS)
    assert not r.logged_in and "pw!" not in r.reason and "password is incorrect" in r.reason


def test_not_configured_when_no_login_id():
    r = run(Script([L.S_EMAIL]), L.Credentials())
    assert r.status == L.NOT_CONFIGURED
