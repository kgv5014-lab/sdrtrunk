"""The web pages refresh on a timer only while they can be seen (app-frame.js whileSeen)."""

import re

from sdrtrunk_transcriber.webapp import WEB_DIR, page

# Pages that ask the transcriber for their lists on a timer.
POLLING = ("index.html", "map.html", "aviation.html", "units.html", "history.html")


def test_the_helper_pauses_hidden_pages_and_catches_up_when_shown():
    js = (WEB_DIR / "app-frame.js").read_text(encoding="utf-8")
    helper = js[:js.index("if (!inApp) return;")]          # outside the app too, before the app-only part
    assert "window.whileSeen = function" in helper
    assert "document.addEventListener('visibilitychange', shown)" in helper
    assert "!document.hidden" in helper and "classList.contains('on')" in helper
    # The app tells the tab it brings to the front.
    assert "pageShown()" in (WEB_DIR / "app.html").read_text(encoding="utf-8")


def test_pages_poll_only_through_the_helper():
    for name in POLLING:
        text = (WEB_DIR / name).read_text(encoding="utf-8")
        script = "\n".join(re.findall(r"<script>(.*?)</script>", text, re.S))
        assert "const refreshEvery = window.whileSeen || setInterval;" in script, name
        assert "refreshEvery(" in script.replace("const refreshEvery", ""), name
        # The only setInterval left on these pages is the PennDOT camera picture while its popup is open.
        left = re.findall(r"^.*\bsetInterval\(.*$", script, re.M)
        assert all("whileSeen || setInterval" in line or "setInterval(still," in line for line in left), (name, left)
        assert "app-frame.js" in page(name), name


def test_the_listen_page_keeps_playing_when_hidden():
    script = (WEB_DIR / "listen.html").read_text(encoding="utf-8")
    # The live stream's "now playing" (also the locked phone's screen) keeps its timer while it plays.
    assert "poll = setInterval(refresh, 2000);" in script
    assert "(window.whileSeen || setInterval)(loadAirMute, 15000);" in script
