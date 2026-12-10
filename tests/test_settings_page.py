"""사용량 팝업(assets/web/usage.html) 안의 설정 화면을 실제 브라우저(Playwright의
Chromium)로 띄워서 확인한다. pywebview 없이 돌리기 위해, Python 쪽 js_api 대신
가짜 window.pywebview.api를 페이지보다 먼저 넣고 pywebviewready를 직접 일으킨다.

Chromium이 필요하다: playwright install chromium
"""

import json
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

USAGE_PAGE = Path(__file__).parent.parent / "usage_widget" / "assets" / "web" / "usage.html"

LIMITS = [
    {"kind": "session", "label": "세션 (5시간)", "percent": 64, "reset_at": None},
    {"kind": "weekly_all", "label": "주간 (전체)", "percent": 82, "reset_at": None},
]


def _initial(screen="settings", refresh_seconds=60, show_autostart=False):
    return {
        "limits": LIMITS,
        "fetched_at": 0,
        "glass": None,
        "opacity": 70,
        "language": "ko",
        "theme": "light",
        "refresh_failed": False,
        "logged_out": False,
        "screen": screen,
        "account": {"email": "user@example.com", "name": "", "organization": ""},
        "settings": {
            "theme": "light",
            "language": "ko",
            "refresh_seconds": refresh_seconds,
            "tray_icon_style": "donut",
            "style_labels": {"donut": "도넛 게이지"},
            "style_previews": {},
            "language_options": {"ko": "한국어", "en": "English"},
            "show_autostart": show_autostart,
            "autostart_enabled": False,
            "reset_alert_enabled": True,
            "show_opacity": True,
            "opacity": 70,
        },
    }


# window.__saveShouldFail이 true면 save_settings()가 실패한다(예: 레지스트리 권한 문제).
# window.__saveResult는 save_settings()가 돌려줄 값(언어를 바꿨을 때의 새 사용량 값).
_FAKE_API = """
window.__saveShouldFail = false;
window.__saveResult = null;
window.__saveCalls = 0;
window.__closeCalls = 0;
window.__opacityCalls = [];
window.pywebview = {
  api: {
    get_initial_data: async () => ({ ...window.__initial, fetched_at: Date.now() - 60000 }),
    save_settings: async (payload) => {
      window.__saveCalls += 1;
      window.__lastPayload = payload;
      if (window.__saveShouldFail) throw new Error("registry access denied");
      return window.__saveResult;
    },
    preview_opacity: () => {},
    set_opacity: (p) => window.__opacityCalls.push(p),
    refresh: async () => null,
    resize_height_by: () => {},
    resize_by: () => {},
    close: () => { window.__closeCalls += 1; },
  },
};
"""


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        yield browser
        browser.close()


@pytest.fixture
def open_page(browser):
    pages = []

    def _open(initial):
        page = browser.new_page(viewport={"width": 360, "height": 480})
        page.add_init_script(f"window.__initial = {json.dumps(initial)};" + _FAKE_API)
        page.goto(USAGE_PAGE.as_uri())
        page.evaluate("window.dispatchEvent(new Event('pywebviewready'))")
        page.wait_for_function("document.querySelectorAll('#language-select option').length > 0")
        pages.append(page)
        return page

    yield _open
    for page in pages:
        page.close()


@pytest.fixture
def page(open_page):
    return open_page(_initial())


def _change_theme(page, theme):
    calls_before = page.evaluate("window.__saveCalls")
    page.select_option("#theme-select", theme)
    page.wait_for_function(f"window.__saveCalls > {calls_before}")


def test_opens_on_settings_screen_when_asked(page):
    assert page.locator("#scr-set").is_visible()
    assert not page.locator("#scr-usage").is_visible()


def test_gear_and_back_switch_screens(open_page):
    page = open_page(_initial(screen="usage"))
    assert page.locator("#scr-usage").is_visible()
    page.click("#scr-usage .js-gear")
    assert page.locator("#scr-set").is_visible()
    page.click("#btn-back")
    assert page.locator("#scr-usage").is_visible()


def test_settings_screen_does_not_auto_close(page):
    # 드롭다운 목록이 창 밖으로 펼쳐지면 마우스가 벗어난 것으로 잡힐 수 있다.
    page.wait_for_timeout(350)
    page.evaluate("document.dispatchEvent(new Event('mouseleave')); window.dispatchEvent(new Event('blur'))")
    page.wait_for_timeout(350)
    assert page.evaluate("window.__closeCalls") == 0
    # 대신 닫기 버튼은 늘 보인다.
    page.click("#scr-set .js-close-always")
    assert page.evaluate("window.__closeCalls") == 1


def test_failed_save_shows_failure_until_next_success(page):
    hint = page.locator("#autosave-hint")

    page.evaluate("window.__saveShouldFail = true")
    _change_theme(page, "dark")
    # 예전엔 저장이 실패해도 "바로 저장됩니다"가 그대로 남아 있었다.
    page.wait_for_function("document.getElementById('autosave-hint').classList.contains('failed')")
    assert hint.text_content() == "저장하지 못한 변경 사항이 있습니다. 다시 시도해 주세요."

    # 잠깐 떴다 사라지면 놓치므로, 다음 저장이 성공할 때까지 남아 있어야 한다.
    page.wait_for_timeout(1200)
    assert "failed" in hint.get_attribute("class")

    page.evaluate("window.__saveShouldFail = false")
    _change_theme(page, "light")
    page.wait_for_function("!document.getElementById('autosave-hint').classList.contains('failed')")
    assert hint.text_content() == "변경 사항은 바로 저장됩니다"


def test_failure_message_follows_language_change(page):
    page.evaluate("window.__saveShouldFail = true")
    page.select_option("#language-select", "en")
    page.wait_for_function("document.getElementById('autosave-hint').classList.contains('failed')")

    assert page.locator("#autosave-hint").text_content() == "Some changes couldn't be saved. Please try again."


def test_language_change_relabels_screen_and_repaints_usage(page):
    page.evaluate(
        "window.__saveResult = { limits: ["
        "{kind: 'session', label: 'Session (5h)', percent: 64, reset_at: null},"
        "{kind: 'weekly_all', label: 'Weekly (all)', percent: 82, reset_at: null}], fetched_at: Date.now() }"
    )
    page.select_option("#language-select", "en")
    page.wait_for_function("window.__saveCalls > 0")
    assert page.locator("#scr-set .v2-title").inner_text() == "Settings"
    assert page.locator("#interval-select option:checked").inner_text() == "1 min"
    page.wait_for_function("document.querySelector('.ring-name').textContent === 'Session (5h)'")


def test_interval_is_chosen_from_list(page):
    options = page.eval_on_selector_all("#interval-select option", "els => els.map(e => e.value)")
    assert options == ["10", "30", "60", "300", "900", "1800", "3600", "custom"]
    assert page.locator("#interval-select option[value='30']").inner_text() == "30초"
    assert not page.locator("#interval-custom-row").is_visible()
    page.select_option("#interval-select", "900")
    page.wait_for_function("window.__saveCalls > 0")
    assert page.evaluate("window.__lastPayload.refresh_seconds") == 900


def test_custom_interval_in_seconds(page):
    # "직접 입력"을 고르기만 해서는 저장하지 않고, 초를 넣은 뒤에 저장한다.
    page.select_option("#interval-select", "custom")
    assert page.locator("#interval-custom-row").is_visible()
    page.wait_for_timeout(200)
    assert page.evaluate("window.__saveCalls") == 0
    page.fill("#interval-custom", "45")
    page.press("#interval-custom", "Enter")
    page.wait_for_function("window.__saveCalls > 0")
    assert page.evaluate("window.__lastPayload.refresh_seconds") == 45


def test_custom_interval_is_capped_and_bad_input_reverts(page):
    # 파이썬(webui.py)도 5초~1일로 막지만, 화면 숫자가 따로 놀지 않게 입력칸도 맞춘다.
    page.select_option("#interval-select", "custom")
    page.fill("#interval-custom", "5000000")
    page.press("#interval-custom", "Enter")
    page.wait_for_function("window.__saveCalls > 0")
    assert page.input_value("#interval-custom") == "86400"
    assert page.evaluate("window.__lastPayload.refresh_seconds") == 86400

    calls = page.evaluate("window.__saveCalls")
    page.fill("#interval-custom", "")
    page.press("#interval-custom", "Enter")
    page.wait_for_timeout(200)
    assert page.input_value("#interval-custom") == "86400"
    assert page.evaluate("window.__saveCalls") == calls


def test_saved_value_outside_list_opens_as_custom(open_page):
    # 예전 숫자 입력칸에서 저장해 둔 값(예: 120초)이 목록에 없다고 바뀌면 안 된다.
    page = open_page(_initial(refresh_seconds=120))
    assert page.input_value("#interval-select") == "custom"
    assert page.locator("#interval-custom-row").is_visible()
    assert page.input_value("#interval-custom") == "120"
    # 다른 설정을 바꿔 저장해도 120초가 그대로 간다.
    _change_theme(page, "dark")
    assert page.evaluate("window.__lastPayload.refresh_seconds") == 120


def test_reset_alert_switch_is_saved(page):
    assert page.is_checked("#reset-alert")
    page.click("#reset-alert")
    page.wait_for_function("window.__saveCalls > 0")
    assert page.evaluate("window.__lastPayload.reset_alert_enabled") is False


def test_opacity_slider_saves_on_release(page):
    assert page.locator("#opacity-row").is_visible()
    page.eval_on_selector("#opacity", "el => { el.value = 50; el.dispatchEvent(new Event('input')); el.dispatchEvent(new Event('change')); }")
    assert page.evaluate("window.__opacityCalls") == [50]
    assert page.locator("#opacity-value").inner_text() == "50%"


def test_autostart_is_sent_only_when_its_switch_changes(open_page):
    # 예전엔 테마만 바꿔도 자동 실행 값을 같이 보내서 레지스트리를 다시 썼다 -- 소스로
    # 실행 중인 개발 PC에서는 exe로 등록된 자동 실행이 python 명령으로 바뀌었다.
    page = open_page(_initial(show_autostart=True))
    _change_theme(page, "dark")
    assert "autostart" not in page.evaluate("window.__lastPayload")

    calls_before = page.evaluate("window.__saveCalls")
    page.click("#autostart")
    page.wait_for_function(f"window.__saveCalls > {calls_before}")
    assert page.evaluate("window.__lastPayload.autostart") is True


def test_autostart_row_hidden_where_unsupported(page):
    assert not page.locator("#autostart-row").is_visible()
