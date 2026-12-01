"""Regenerate the screenshots referenced by docs/defects.md.

Each scenario is submitted first; only then a caption bar is added to the page, so the caption
cannot influence the result. Requires the same dependencies as the tests plus the Firefox build:

    .venv/bin/python -m playwright install chromium firefox
    .venv/bin/python tools/make_evidence.py            # or: docker compose run --rm tests python tools/make_evidence.py
"""

from datetime import date, datetime, timedelta
from pathlib import Path

from playwright.sync_api import Browser, Page, sync_playwright

BASE_URL = "https://rcsi-science.github.io/demo-roomly/"
OUTPUT = Path("docs/evidence")
TOMORROW = (date.today() + timedelta(days=1)).isoformat()

VALID = {
    "room": "small",
    "date": TOMORROW,
    "startTime": "10:00",
    "endTime": "11:00",
    "participants": "3",
    "name": "Иван Петров",
    "email": "ivan.petrov@company.ru",
}
FIELDS = ("date", "startTime", "endTime", "participants", "name", "email")

CAPTION_STYLE = "margin:0;padding:8px 12px;background:#111;color:#fff;font:14px/1.4 monospace;white-space:nowrap"


def fill(page: Page, **overrides: str) -> None:
    values = {**VALID, **overrides}
    page.goto(BASE_URL, wait_until="domcontentloaded")
    page.select_option("#room", values["room"])
    for field in FIELDS:
        page.locator(f'[name="{field}"]').fill(values[field])


def submit(page: Page, **overrides: str) -> str:
    fill(page, **overrides)
    page.click("button[type=submit]")
    page.wait_for_timeout(200)
    return page.locator("#form-status").inner_text().replace("\n", " ")


def shoot(page: Page, name: str, caption: str) -> None:
    page.evaluate(
        "([style, text]) => { const bar = document.createElement('div');"
        " bar.style.cssText = style; bar.textContent = text; document.body.prepend(bar); }",
        [CAPTION_STYLE, caption],
    )
    page.screenshot(path=str(OUTPUT / f"{name}.png"), full_page=True)
    print(f"{name}.png  {caption}")


def type_participants(page: Page, text: str) -> str:
    """The same as submit(), but the number is typed key by key, the way a user does it."""
    fill(page, participants="")
    page.locator("#participants").click()
    page.keyboard.type(text, delay=30)
    page.click("button[type=submit]")
    page.wait_for_timeout(200)
    return page.locator("#form-status").inner_text().replace("\n", " ")


def firefox_reload_keeps_values(browser: Browser) -> None:
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    fill(page)
    page.click("button[type=submit]")
    page.wait_for_timeout(200)
    page.screenshot(path=str(OUTPUT / "bug-05a_firefox_before_reload.png"), full_page=True)
    page.reload(wait_until="domcontentloaded")
    labels = {"room": "Переговорная", "date": "Дата", "startTime": "Начало", "endTime": "Окончание",
              "participants": "Участники", "name": "Имя", "email": "Почта"}
    kept = [labels[f] for f in ("room", *FIELDS) if page.locator(f'[name="{f}"]').input_value()]
    shoot(page, "bug-05_firefox_after_reload",
          f"BUG-05 | Firefox {browser.version} | после F5 заполнены поля: {', '.join(kept)}"
          f" | статус: {page.locator('#form-status').inner_text() or '<пусто>'}")
    page.close()


def main() -> None:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        chromium = p.chromium.launch()
        page = chromium.new_page(viewport={"width": 1280, "height": 900})
        print("chromium:", chromium.version)

        result = submit(page)
        shoot(page, "pass_valid_booking", f"PASS | корректная бронь | {result}")

        result = submit(page, room="", date="", startTime="", endTime="", participants="", name="", email="")
        shoot(page, "pass_required_fields", "PASS | отправка пустой формы | " + result)

        result = submit(page, date=(date.today() - timedelta(days=1)).isoformat())
        shoot(page, "pass_past_date", f"PASS | дата вчера | {result}")

        now = datetime.now()
        past_start = (now - timedelta(minutes=120)).strftime("%H:%M")
        past_end = (now - timedelta(minutes=60)).strftime("%H:%M")
        result = submit(page, date=date.today().isoformat(), startTime=past_start, endTime=past_end)
        shoot(page, "bug-01_past_time_today",
              f"BUG-01 | время браузера: {now:%Y-%m-%d %H:%M:%S} | слот {past_start}–{past_end} прошёл | {result}")

        result = submit(page, endTime="10:00")
        shoot(page, "bug-02a_zero_duration", f"BUG-02 | начало = окончание (10:00–10:00) | {result}")

        result = submit(page, endTime="10:10")
        shoot(page, "bug-02b_duration_under_30_min", f"BUG-02 | длительность 10 минут | {result}")

        result = submit(page, endTime="15:00")
        shoot(page, "bug-02c_duration_over_4_hours", f"BUG-02 | длительность 5 часов | {result}")

        result = submit(page, email="ivan.petrov@@company.ru")
        shoot(page, "bug-03_email_validation", f"BUG-03 | почта = ivan.petrov@@company.ru | {result}")

        payload = "<img src=x onerror=\"document.title='XSS-FIRED'\">"
        result = submit(page, name=payload)
        shoot(page, "obs-xss-in-name",
              f"Замечание | имя = {payload} | после отправки document.title = {page.title()!r}")

        result = type_participants(page, "2.5")
        shoot(page, "bug-04_fractional_participants",
              f"BUG-04 | «2.5» введено посимвольно с клавиатуры | {result}")

        result = type_participants(page, "25e-1")
        shoot(page, "bug-04_fractional_participants_via_exponent",
              f"BUG-04 | «25e-1» (= 2.5) введено с клавиатуры | {result}")

        result = submit(page, room="medium", participants="11")
        shoot(page, "obs-capacity-message-grammar", f"Наблюдание | Средняя + 11 участников | {result}")

        result = submit(page, name="А" * 300)
        width = page.evaluate("() => document.documentElement.scrollWidth")
        shoot(page, "obs-long-name-layout",
              f"Наблюдание | имя из 300 символов | ширина документа {width} px при окне 1280 px | {result[:48]}…")
        chromium.close()

        firefox = p.firefox.launch()
        print("firefox:", firefox.version)
        firefox_reload_keeps_values(firefox)
        firefox.close()


if __name__ == "__main__":
    main()
