"""以 Edge 原生键盘事件核对离线文件的受阻采样与有符号峰值。"""
import argparse
import base64
from copy import deepcopy
import itertools
import json
from pathlib import Path

from cspace_offline_browser import Browser,ROOT,browser_path,workspace
from studio.cspace_plot import page_bytes


def payload(path):
    page=path.read_text("utf8")
    return json.loads(page.split('id="payload">',1)[1].split("</script>",1)[0])


def enter(browser):
    for kind in ("keyDown","keyUp"):
        browser.call("Input.dispatchKeyEvent",type=kind,key="Enter",code="Enter",windowsVirtualKeyCode=13,
                     nativeVirtualKeyCode=13,text="\r" if kind=="keyDown" else "")


def segment_check(browser,path):
    data=payload(path)
    expected=[]
    for route in data["routes"]:
        for hit,group in itertools.groupby(enumerate(route["samples"]),lambda item:item[1][6]):
            if hit:
                points=list(group)
                expected.append((points[0][1][0],route["label"],points[0][0],points[-1][0],points[-1][1][0]))
    expected.sort(key=lambda item:item[0])
    browser.open(path)
    browser.js("slider.focus()")
    browser.key("Home",36)
    assert browser.js("el('jump-next').disabled")==bool(not expected)
    if not expected:
        assert "没有受阻点" in browser.js("el('jump-note').textContent")
        return []
    browser.key("Tab",9)  # play, previous segment, next segment
    browser.key("Tab",9)
    browser.key("Tab",9)
    assert browser.js("document.activeElement.id")=="jump-next"
    descriptions=[]
    for start,label,first,last,end in expected:
        enter(browser)
        seen=browser.js("[progress[+slider.value],document.activeElement.id,el('jump-note').textContent]")
        assert seen[0]==start,(start,seen)
        note=browser.js("el('jump-note').textContent")
        assert label in note and str(last-first+1)+" 个采样受阻" in note,note
        assert ("第 "+str(first+1)+("–"+str(last+1) if last!=first else "")+" 点") in note
        if last!=first:
            browser.key("Tab",9)
            assert browser.js("document.activeElement.id")=="jump-edge"
            enter(browser)
            assert browser.js("progress[+slider.value]")==end
            enter(browser)
            assert browser.js("progress[+slider.value]")==start
            browser.js("el('jump-next').focus()")
        descriptions.append(note)
    browser.js("el('jump-prev').focus()")
    enter(browser)
    assert browser.js("el('jump-note').textContent")==descriptions[(len(descriptions)-2)%len(descriptions)]
    return descriptions


def exercise(tmp,large,screenshot):
    samples=ROOT/"assets/tutorials"
    regular=samples/"双轴离线对照.html"
    trial=samples/"手柄试走反馈双图.html"
    def make(name,data,index=0):
        out=tmp/name
        out.write_bytes(page_bytes(data,index=index))
        return out
    with Browser(browser_path(),tmp) as browser:
        browser.size(390,780)
        normal=segment_check(browser,regular)
        browser.js("play.click();el('jump-next').focus()")
        enter(browser)
        assert browser.js("play.textContent")=="播放"
        frozen=browser.js("[slider.value,el('jump-note').textContent]")
        browser.js("project.value='XZ';project.dispatchEvent(new Event('change'))")
        assert browser.js("new Promise(resolve=>setTimeout(()=>resolve([slider.value,el('jump-note').textContent]),130))")==frozen
        big=segment_check(browser,large) if large else None
        # Synthetic density stress only; these flags are not physical contacts.
        sparse=None
        if large:
            stress=payload(regular)
            for route,hits in zip(stress["routes"],({0,49998},{49998,99999})):
                route["samples"]=[[i/99999,i/1000,10,0,0,0,i in hits] for i in range(100000)]
            sparse=segment_check(browser,make("界面夹具每路十万点四个红叉.html",stress))
            assert len(sparse)==4
        # Two grids, a common start, observations present on only one route,
        # and a failed inverse with no sample after its last valid position.
        mixed=payload(regular)
        for route,points,hits in zip(mixed["routes"],([0,.1,.2,.4,.7,1],[.1,.15,.2,.3]),
                                     ([1,2,4],[0,2,3])):
            route["samples"]=[row.copy() for row in route["samples"][:len(points)]]
            for i,(row,u) in enumerate(zip(route["samples"],points)):
                row[0],row[6]=u,i in hits
        mixed["routes"][1]["reason"]="测试夹具：到达关节限位"
        partial=segment_check(browser,make("两套不同采样时标.html",mixed))
        assert len(partial)==4
        browser.js("slider.focus();slider.value=progress.indexOf(.15);slider.dispatchEvent(new Event('input'))")
        assert "没有采样" in browser.js("el('readout').rows[0].innerText")
        assert browser.js("el('angle').querySelector('circle').getAttribute('visibility')")=="hidden"
        assert not browser.js("el('gap').textContent")
        browser.key("End",35)
        assert "没有有效构型" in browser.js("el('readout').rows[1].innerText")
        none=deepcopy(mixed)
        for route in none["routes"]:
            for row in route["samples"]:
                row[6]=False
        assert not segment_check(browser,make("未测到受阻.html",none))

        browser.open(trial)
        data=payload(trial)
        rows=data["routes"][0]["samples"]
        result=[]
        browser.js("el('jump-prev').focus()")
        for i in range(2):
            if i:
                browser.key("Tab",9)
            enter(browser)
            row=max((r for r in rows if r[7+i] is not None),key=lambda r:abs(r[7+i]-r[1+i]))
            assert browser.js("Number(slider.value)")==row[11]
            note=browser.js("el('jump-note').textContent")
            assert data["names"][i] in note and "第 "+str(row[11])+" 步" in note
            signed=note.split("目标−反馈 ")[1].split("°")[0]
            assert signed.startswith("+")==(row[7+i]>row[1+i])
            assert abs(float(signed)-(row[7+i]-row[1+i]))<.00005
            result.append(dict(axis=data["names"][i],step=row[11],signed_deg=row[7+i]-row[1+i]))
        assert browser.js("document.documentElement.scrollWidth<=innerWidth")
        if screenshot:
            browser.size(920,845)
            screenshot.write_bytes(base64.b64decode(browser.call("Page.captureScreenshot",format="png")["data"]))
        # All missing on one axis. On the other, a real zero can first occur
        # after missing targets; a tied nonzero peak must keep the first sign.
        values=rows[:4]
        data["routes"][0]["samples"]=values
        for i,r in enumerate(values):
            r[7]=None
            r[2]=10.
            r[8]=None if i==0 else 10.
        browser.open(make("缺目标与零偏差.html",data))
        assert browser.js("el('jump-prev').disabled && !el('jump-next').disabled")
        assert "无可比目标" in browser.js("el('jump-note').textContent")
        browser.js("el('jump-next').focus()")
        enter(browser)
        zero=browser.js("el('jump-note').textContent")
        assert "3 步均为 0°" in zero and browser.js("+slider.value")==1
        values[1][8]=8.
        values[2][8]=12.
        browser.open(make("绝对峰值相等.html",data))
        browser.js("el('jump-next').focus()")
        enter(browser)
        assert "−反馈 -2°" in browser.js("el('jump-note').textContent") and browser.js("+slider.value")==1
        errors=[e for e in browser.events if e.get("method")=="Runtime.exceptionThrown"]
        remote=[e for e in browser.events if e.get("method")=="Network.requestWillBeSent"
                and not e["params"]["request"]["url"].startswith(("file:","data:","about:"))]
        assert not errors and not remote
        return dict(browser=browser.version,real_route=normal,large_real_route=big,sparse_synthetic_100k=sparse,mixed_grid_fixture=partial,
                    real_gamepad_peaks=result,zero_error=zero,missing_target_disabled=True,earliest_tie=True,
                    navigation_pauses_playback=True,projection_keeps_selection=True,
                    narrow_width_px=390,keyboard="Tab / Enter / Home / End",external_resources=0)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--large",type=Path,help="可选：新版模板生成的每路十万采样离线 HTML")
    p.add_argument("--report",type=Path)
    p.add_argument("--screenshot",type=Path)
    args=p.parse_args()
    with workspace() as tmp:
        report=exercise(tmp,args.large.resolve() if args.large else None,args.screenshot)
    text=json.dumps(report,ensure_ascii=False,indent=2)
    if args.report:
        args.report.write_text(text+"\n","utf8")
    print(text)
