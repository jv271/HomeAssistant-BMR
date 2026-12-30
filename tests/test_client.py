"""Login and clock requests of the BMR client, against a fake controller."""
from datetime import date, datetime, timedelta

import pytest

from custom_components.bmr.client import AuthException, Bmr


def bmr_hash(value: str, day: int) -> str:
    return "".join(f"{ord(c) ^ (day << 2):02x}" for c in value).upper()


class FakeResponse:
    def __init__(self, text: str) -> None:
        self._text = text

    async def text(self) -> str:
        return self._text

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args) -> bool:
        return False


class FakeController:
    """Accepts logins hashed with `day`, answers data requests with NULs until logged in."""

    def __init__(self, day: int, clock: str = "2026-12-2618:35") -> None:
        self.day, self.clock, self.logged_in, self.calls = day, clock, False, []

    def post(self, url, data=None, headers=None, timeout=None):
        path = url.rsplit("/", 1)[1]
        fields = {field[0]["name"]: field[2] for field in data._fields}
        self.calls.append(path)
        if path == "menu.html":
            self.logged_in = (fields["loginName"], fields["passwd"]) == (
                bmr_hash("user", self.day), bmr_hash("pass", self.day))
            return FakeResponse("<html>menu</html>" if self.logged_in else "<html>res_error_title</html>")
        if not self.logged_in:
            return FakeResponse("\0" * 20)
        if path == "loadDateTime":
            return FakeResponse(self.clock + "\0")
        if path == "saveDateTime":
            self.clock = fields["dateTime"]
            return FakeResponse("")
        return FakeResponse("25")


def make_client(day: int) -> tuple[Bmr, FakeController]:
    controller = FakeController(day)
    return Bmr("http://bmr", "user", "pass", False, controller), controller


async def test_login_once_and_retry_once() -> None:
    client, controller = make_client(date.today().day)
    assert await client.getNumCircuits() == 25
    assert controller.calls == ["numOfRooms", "menu.html", "numOfRooms"]


@pytest.mark.parametrize("offset", [1, -1])
async def test_login_with_controller_clock_on_another_day(offset: int) -> None:
    client, controller = make_client((date.today() + timedelta(days=offset)).day)
    assert await client._post("numOfRooms") == "25"
    assert client._day_offset == offset
    # the accepted day is tried first next time
    controller.logged_in = False
    client._last_auth = None
    controller.calls.clear()
    await client._post("numOfRooms")
    assert controller.calls == ["numOfRooms", "menu.html", "numOfRooms"]


async def test_wrong_password_does_not_storm() -> None:
    client, controller = make_client(99)  # no day matches
    with pytest.raises(AuthException):
        await client._post("numOfRooms")
    assert len(controller.calls) == 4  # the request and three logins


async def test_read_and_set_clock() -> None:
    client, controller = make_client(date.today().day)
    assert await client.getDateTime() == (datetime(2026, 12, 26, 18, 35), False)
    await client.setDateTime(datetime(2026, 12, 26, 18, 41, 30))
    assert controller.clock == "2026-12-2618:41"
    controller.clock = "2026-12-2618:41:07"
    assert await client.getDateTime() == (datetime(2026, 12, 26, 18, 41, 7), True)
