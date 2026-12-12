"""在真实浏览器读取高密度的单文件双图，验证游标仍能访问每个未简化的采样。"""
import argparse
import json
from pathlib import Path
from statistics import median
from time import perf_counter

from cspace_offline_browser import Browser,browser_path,workspace


if __name__=="__main__":
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("html",type=Path)
    ap.add_argument("--report",type=Path,required=True)
    a=ap.parse_args()
    with workspace() as t,Browser(browser_path(),t) as b:
        b.size(1140,835)
        start=perf_counter()
        b.open(a.html.resolve())
        load_s=perf_counter()-start
        proof=b.js("""(()=>{let b=routes.map(r=>r.samples),span=b[0].length;
        if(b.length!==2||span<100000||b[1].length!==span)throw Error('此专项要求每路 10 万采样');
        let times=[],selected=0,checked=0;
        // Same input events as dragging the slider. Verify every displayed numeric field.
        for(let n of [0,1,211,1709,10101,30203,50001,79853,99997,99998,99999]){
         let s=performance.now();slider.value=n;slider.dispatchEvent(new Event('input'));times.push(performance.now()-s);
         let rows=[...el('readout').rows];if(rows.length!==2)throw Error('missing rows');
         for(let k=0;k<2;k++){let v=b[k][n];let nums=[...rows[k].cells].slice(1,6).map(x=>Number(x.textContent));
          if(!nums.every((x,i)=>Math.abs(x-v[i+1])<=.000501))throw Error('wrong station');
          if((rows[k].cells[6].textContent==='受阻')!==v[6])throw Error('wrong blocked state');checked++}
         selected++}
        let start=performance.now();project.value='XZ';project.dispatchEvent(new Event('change'));
        let proj=performance.now()-start;
        return {stations_per_route:span,selected,cells_checked:checked*6,cursor_ms:times,
        projection_switch_ms:proj,blocked:b.map(r=>r.reduce((n,x)=>n+Number(x[6]),0)),
        path_command_count:el('angle').querySelector('path').getAttribute('d').match(/[ML]/g).length,
        last_label:el('position').textContent}})()""")
        assert proof["blocked"]==[5320,0] and proof["last_label"]=="100.0% · 100000/100000",proof
        assert 2<proof["path_command_count"]<proof["stations_per_route"]
        requests=[e["params"]["request"]["url"] for e in b.events if e.get("method")=="Network.requestWillBeSent"]
        assert requests and all(r.startswith(("file:","data:","about:")) for r in requests)
        proof.update(browser=b.version,file_bytes=a.html.stat().st_size,open_wall_s=round(load_s,3),
                     median_cursor_ms=median(proof["cursor_ms"]),external_requests=0,
                     note="耗时为本机当前负载下的单次观察。线条像素显示可简化，游标始终读取原采样。")
    a.report.write_text(json.dumps(proof,ensure_ascii=False,indent=2)+"\n","utf8")
    print(json.dumps(proof,ensure_ascii=False))
