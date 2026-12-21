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


@pytest.mark.skipif(not shutil.which("node"), reason="optional headless JS check")
def test_health_and_second_look_controls():
    js = page("dashboard.html").split("<script>")[1].split("</script>")[0]
    html = page("dashboard.html")
    assert 'href="accuracy"' in html
    assert 'window.pageSeen && !window.pageSeen()' in js
    assert 'revision===token' in js
    setup = """
const assert = require('node:assert/strict');
const elements = {};
function make(){return {
  kids:[],replaceChildren(){this.kids=[];},append(...args){this.kids.push(...args);},
  setAttribute(){},style:{}
};}
const document={createElement:make,getElementById(id){return elements[id] ??= make();}};
const window={pageSeen:()=>true};
const localStorage={getItem(){return null;}};
let sent=[];
const state={available:true,on:true,can_run:true,tonight:{looked:15,changed:3,most:300}};
async function fetch(url,opts){
  sent.push([url,opts.method]);
  return {ok:true,json:async()=>state};
}
"""
    test = """
(async()=>{
 drawHealth({enabled:true,deferred:true,reasons:['GPU busy'],cpu_percent:0,free_mb:2048,total_mb:8192,
  drops_ms:0,queue_drops:0,queue:0,gpus:[{index:0,name:'A',percent:79},{index:1,name:'B',percent:20}]});
 assert.equal($('pressure').textContent,'GPU busy');
 const labels=$('gauges').kids.map(k=>k.kids[0].textContent);
 assert(labels.includes('GPU 0 · A') && labels.includes('GPU 1 · B'));
 assert.equal($('gauges').kids[0].kids[1].textContent,'0%');
 assert.equal($('gauges').kids[1].kids[1].textContent,'75%');
 drawHealth(null);
 assert.equal($('gauges').kids.length,0);
 assert.equal(percent(null),'—');
 drawLook(null);
 assert($('power').hidden && $('hold').hidden && $('runNow').hidden);
 drawLook(state);
 assert.equal($('budget').value,15);
 assert.equal($('budget').max,300);
 assert(!$('runNow').hidden);
 await Promise.all([$('runNow').onclick(),$('runNow').onclick()]);
 await $('hold').onclick();
 drawLook({...state,paused_until:100,can_run:false});
 assert($('runNow').hidden);
 await $('hold').onclick();
 await $('power').onclick();
 drawLook({...state,on:false,can_run:false});
 assert($('hold').hidden);
 await $('power').onclick();
 assert.deepEqual(sent,['run','pause','resume','off','on'].map(x=>['api/second-look/'+x,'POST']));
 fetch=async()=>({ok:false,json:async()=>({detail:'busy'})});
 await $('runNow').onclick();
 assert($('reviewNote').textContent.includes('busy'));
 assert(!$('power').disabled);
 window.pageSeen=()=>false;
 fetch=async()=>{throw Error('unexpected hidden request');};
 await refresh();
 assert.equal(next,0);
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
    subprocess.run(["node"], input=(setup + js[:js.index("function layout()")] + test).encode(), check=True)


@pytest.mark.skipif(not shutil.which("node"), reason="optional headless JS check")
def test_dashboard_queue_and_loss_render():
    js = page("dashboard.html").split("<script>")[1].split("</script>")[0]
    renderer = js[js.index("function node("):js.index("let changing=")]
    harness = """
const assert = require('node:assert/strict');
const elements = {};
function element(){
  return {children: [], append(...items){this.children.push(...items)},
    replaceChildren(){this.children=[]}, get childElementCount(){return this.children.length},
    setAttribute(){}};
}
const document = {createElement: element};
const $ = id => elements[id] ??= element();
"""
    checks = """
drawHealth({enabled:true, summary_stats:{ready:2,pending:4,paused:true,paused_s:61,oldest_s:12,jobs_per_min:4},
            loss_reports:[{at:1,tuner:'<test>',loss_ms:40}]});
assert.equal(elements.summaryMetrics.childElementCount,5);
assert.equal(elements.lossRows.childElementCount,1);
assert.equal(elements.summaryMetrics.children[3].children[1].textContent,'Paused');
drawHealth(null);
assert.equal(elements.summaryMetrics.childElementCount,0);
assert.equal(elements.lossRows.childElementCount,0);
"""
    subprocess.run(["node", "-"], input=harness + renderer + checks, encoding="utf8", check=True)
