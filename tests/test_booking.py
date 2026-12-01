from datetime import date, datetime, time, timedelta, timezone
from typing import TypedDict
from urllib.parse import urlparse

import pytest
from playwright.sync_api import Locator, Page, Request, expect

STATUS_SUCCESS = "Бронирование создано."
STATUS_ERROR = "Проверьте, пожалуйста, заполнение формы."

ROOM_FIELD = "Переговорная"
FIELD_LABELS = {
    "date": "Дата",
    "startTime": "Начало",
    "endTime": "Окончание",
    "participants": "Участники",
    "name": "Ваше имя",
    "email": "Рабочая почта",
}

REQUIRED_ERRORS = {
    "room": "Выберите комнату.",
    "date": "Укажите дату.",
    "startTime": "Укажите время начала.",
    "endTime": "Укажите время окончания.",
    "participants": "Укажите количество участников.",
    "name": "Укажите имя.",
    "email": "Укажите рабочую почту.",
}

# "Yesterday" only makes sense relative to the browser, see browser_today().
YESTERDAY = "<yesterday>"


class FormValues(TypedDict, total=False):
    room: str
    date: str
    startTime: str
    endTime: str
    participants: str
    name: str
    email: str


VALID_BOOKING: FormValues = {
    "room": "small",
    "date": "<tomorrow>",
    "startTime": "10:00",
    "endTime": "11:00",
    "participants": "3",
    "name": "Иван Петров",
    "email": "ivan.petrov@company.ru",
}


def browser_today(page: Page) -> date:
    """Today as the browser sees it.

    The form is validated against the browser clock, and the browser may live in another
    time zone than pytest (the Docker image runs in UTC), so `date.today()` is not reliable.
    """
    return date.fromisoformat(
        page.evaluate(
            "() => { const d = new Date();"
            " return [d.getFullYear(), String(d.getMonth() + 1).padStart(2, '0'),"
            " String(d.getDate()).padStart(2, '0')].join('-'); }"
        )
    )


def field_error(page: Page, field: str) -> Locator:
    # The message is checked by text, not by visibility: the error placeholder is always 17px
    # high (`.field-error { min-height: 17px }`), so `to_be_visible()` passes for empty errors too.
    return page.locator(f'[data-error-for="{field}"]')


def shown_errors(page: Page) -> dict[str, str]:
    return {
        field: field_error(page, field).inner_text()
        for field in REQUIRED_ERRORS
        if field_error(page, field).inner_text()
    }


def fill_form(page: Page, **overrides: str) -> None:
    """Fill the form the way a user does: a complete valid booking with some fields replaced."""
    values = {**VALID_BOOKING, **overrides}
    if values["date"] == "<tomorrow>":
        values["date"] = (browser_today(page) + timedelta(days=1)).isoformat()
    elif values["date"] == YESTERDAY:
        values["date"] = (browser_today(page) - timedelta(days=1)).isoformat()

    page.get_by_label(ROOM_FIELD).select_option(values["room"])
    for field, label in FIELD_LABELS.items():
        page.get_by_label(label).fill(values[field])


def submit(page: Page) -> None:
    page.get_by_role("button", name="Забронировать").click()


def freeze_browser_clock(page: Page, day: date) -> datetime:
    """Freeze the browser clock at noon of `day` in the browser's own time zone.

    Must be called before `page.goto()`: the app computes "today" while initialising.
    Returns the frozen moment, which lets the caller verify that the clock took effect.
    """
    offset = page.evaluate("() => new Date().getTimezoneOffset()")  # minutes behind UTC
    frozen_at = datetime.combine(day, time(12, 0), tzinfo=timezone(timedelta(minutes=-offset)))
    page.clock.set_fixed_time(frozen_at)
    return frozen_at


def test_successful_booking(page: Page, base_url: str) -> None:
    """Checklist F1, G1, G2: a valid booking is confirmed and leaves no trace behind."""
    requests: list[Request] = []
    page.on("request", lambda request: requests.append(request))
    page.goto(base_url)
    tomorrow = (browser_today(page) + timedelta(days=1)).isoformat()

    fill_form(page, date=tomorrow)
    submit(page)

    status = page.get_by_role("status")
    expect(status).to_contain_text(STATUS_SUCCESS)
    expect(status).to_contain_text(f"Малая, {tomorrow}, 10:00–11:00 · Иван Петров")
    expect(page.locator(".field.has-error")).to_have_count(0)

    # Data is not sent anywhere: submitting adds no form parameters to the address (that is how a
    # plain GET form would leak them) and issues no requests other than GET for the page assets.
    assert urlparse(page.url).query == "", f"The form was submitted as URL parameters: {page.url}"
    sent = [f"{request.method} {request.url}" for request in requests if request.method != "GET"]
    assert sent == [], f"The form sent data: {sent}"

    # Data is not stored: after a reload the form and the status are empty again.
    # Firefox restores the form state on reload (BUG-05), so this check fails there on purpose.
    page.reload()
    expect(status).to_have_text("")
    expect(page.get_by_label(ROOM_FIELD)).to_have_value("")
    for label in FIELD_LABELS.values():
        expect(page.get_by_label(label)).to_have_value("")


@pytest.mark.parametrize(
    ("overrides", "expected_errors"),
    [
        pytest.param({"participants": "5"}, {"participants": "В комнате максимум 4 участника."},
                     id="participants-over-room-capacity"),
        pytest.param({"room": "large", "participants": "21"},
                     {"participants": "Количество участников — от 1 до 20."}, id="participants-over-20"),
        pytest.param({"participants": "0"}, {"participants": "Количество участников — от 1 до 20."},
                     id="zero-participants"),
        pytest.param({"endTime": "09:00"}, {"endTime": "Время окончания должно быть позже начала."},
                     id="end-before-start"),
        pytest.param({"date": YESTERDAY}, {"date": "Дата не может быть в прошлом."},
                     id="date-in-the-past"),
        pytest.param({"email": "ivan.petrov@company"}, {"email": "Введите корректную рабочую почту."},
                     id="email-without-domain"),
        pytest.param({"name": "   "}, {"name": "Укажите имя."}, id="whitespace-only-name"),
        pytest.param(dict.fromkeys(["room", *FIELD_LABELS], ""), REQUIRED_ERRORS,
                     id="all-fields-empty"),
    ],
)
def test_invalid_booking(page: Page, base_url: str, overrides: dict[str, str],
                         expected_errors: dict[str, str]) -> None:
    """Checklist B1, B3, C1, C3, D1, D2, D3, E1: invalid input is rejected with a specific message."""
    page.goto(base_url)

    fill_form(page, **overrides)
    submit(page)

    expect(page.get_by_role("status")).to_have_text(STATUS_ERROR)
    assert shown_errors(page) == expected_errors


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="BUG-01: a booking for today with a start time that has already passed is accepted",
)
def test_discovered_defect(page: Page, base_url: str) -> None:
    """Checklist C2: a slot that has already passed today must not be booked."""
    frozen_at = freeze_browser_clock(page, date(2026, 12, 1))
    page.goto(base_url)
    # Preconditions raise RuntimeError on purpose: only an AssertionError is the known defect,
    # anything else must surface as a real failure instead of being hidden by xfail.
    if page.evaluate("() => new Date().getTime()") != int(frozen_at.timestamp() * 1000):
        raise RuntimeError("Browser clock was not frozen, the scenario would not be deterministic")

    fill_form(page, date="2026-12-01", startTime="09:00", endTime="10:00")
    submit(page)
    page.screenshot(path="artifacts/browser/bug-01-past-time-today.png", full_page=True)

    status = page.get_by_role("status")
    expect(status).to_contain_text(STATUS_ERROR)
    expect(status).not_to_contain_text(STATUS_SUCCESS)
    assert shown_errors(page), "No field is highlighted, the form reports a booking"
