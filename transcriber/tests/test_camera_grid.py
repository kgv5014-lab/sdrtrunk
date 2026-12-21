"""Exercise the same camera script that the browser executes with a minimal DOM and synthetic views."""
import re
import shutil
import subprocess

import pytest

from sdrtrunk_transcriber.webapp import page


@pytest.mark.skipif(not shutil.which("node"), reason="Node needed for UI checks")
@pytest.mark.parametrize("name", ["app", "map", "dashboard", "cameras"])
def test_inline_scripts_parse(name):
    for script in re.findall(r"<script>(.*?)</script>", page(name + ".html"), re.S):
        subprocess.run(["node", "--check"], input=script.encode(), check=True)


@pytest.mark.skipif(not shutil.which("node"), reason="Node needed for UI checks")
def test_camera_visibility_manual_refresh_and_nearby():
    script = page("cameras.html").split("<script>")[1].split("</script>")[0]
    prelude = """
const assert = require("node:assert/strict");
let target;
class IntersectionObserver { observe(img){target=img;} }
const location={search:"?lat=40&lon=-75"}, window={pageSeen:()=>true};
const localStorage={getItem(){return null;}};
const document={hidden:false, getElementById(){return {value:"0"};},
 createElement(){return {append(){},setAttribute(){},value:"0",isConnected:true}}};
"""
    check = """
assert(nearby);
assert(distance({lat:40,lon:-75})===0);
cameraCard({id:1,lat:40,lon:-75,name:"Demo",views:[{image_id:7}]});
target.refreshImage(true);
assert(!target.src);
target.onScreen=true;
document.hidden=true;
target.refreshImage(true);
assert(!target.src);
document.hidden=false;
target.refreshImage(false);
assert(target.src.startsWith("api/traffic/cameras/7/image?"));
target.onload();
target.src="unchanged";
target.refreshImage(false);
assert.equal(target.src,"unchanged");
window.pageSeen=()=>false;
target.refreshImage(true);
assert.equal(target.src,"unchanged");
"""
    subprocess.run(["node"], input=(prelude + script[:script.index("const favoritesOnly")] + check).encode(),
                   check=True)
