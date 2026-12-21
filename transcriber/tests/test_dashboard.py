"""Local dashboard wiring, refresh rules and client-side filter checks."""
import re
import shutil
import subprocess

import pytest

from sdrtrunk_transcriber.webapp import WEB_DIR, page


def test_dashboard_admin_tabs_and_polling():
    app = page("app.html")
    frame = (WEB_DIR / "app-frame.js").read_text(encoding="utf8")
    for name in ("dashboard", "cameras"):
        tag = re.search(r'<button data-tab="' + name + r'"[^>]*>', app).group()
        assert 'class="admin"' in tag and 'data-more="1"' in tag and f'data-src="{name}"' in tag
        assert f"'{name}': '{name}'" in frame
    html = page("dashboard.html")
    assert "app-frame.js" in html and "window.whileSeen" in html
    assert "include_cameras=false" in html and "innerHTML" not in html
    assert "localStorage.setItem" in html and "120000:30000" in html


@pytest.mark.skipif(not shutil.which("node"), reason="optional headless JS check")
def test_dashboard_filters():
    js = page("dashboard.html").split("<script>")[1].split("</script>")[0]
    start = js.index("function matches(")
    end = js.index("function drawRows(")
    test = """
const assert=require("assert");
const event={roadway:'I-22',county:'Test',full_closure:true};
const opt={tab:'events',closed:true,query:'i-22'};
assert(matches(event,opt));
assert(!matches(event,{...opt,hazmat:true}));
assert(!matches(event,{...opt,county:'Other'}));
assert(!matches(event,{...opt,query:'xyz'}));
assert(matches({...event,full_closure:false},{...opt,hazmat:true,tab:'winter'}));
"""
    subprocess.run(["node", "--check"], input=js, text=True, check=True)
    subprocess.run(["node"], input=js[start:end] + test, text=True, check=True)
