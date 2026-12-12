"""用原始 Pocket 3 图片与带已知内参的两类投影板检验角点检测及样本外误差。"""
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import cv2 as cv
import numpy as np

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.calibration import Board, calibration_arrays, detect_views, fit
from studio.vision import save_image
from studio.vision_source import Processor

REAL=ROOT.parent/"Pocket3/images/calibration_1796465028312"


def roles_for(views):
    return ["holdout" if i%5==2 else "fit" for i in range(len(views))]


def render_views(folder,board):
    width,height=960,540
    K=np.float64([[690,0,473.4],[0,704,274.5],[0,0,1]])
    D=np.float64([-.14,.037,.0011,-.0014,.007])
    cols,rows=board.cols,board.rows
    px=90
    if board.kind=="charuco":
        texture=board.charuco().generateImage((cols*px,rows*px))
    else:
        cols,rows=cols+1,rows+1
        texture=np.repeat(np.repeat(np.indices((rows,cols)).sum(axis=0)%2*255,px,axis=0),px,axis=1).astype(np.uint8)
    ext=np.float64([[0,0,0],[cols,0,0],[cols,rows,0],[0,rows,0]])*board.square_mm
    # 渲染先把平面纹理放进理想针孔像，再逐像素生成指定 Brown 畸变对应的输出图。
    corners=np.float32([[-.5,-.5],[texture.shape[1]-.5,-.5],[texture.shape[1]-.5,texture.shape[0]-.5],[-.5,texture.shape[0]-.5]])
    yy,xx=np.indices((height,width),dtype=np.float32)
    uv=np.stack([xx,yy],axis=-1)
    rays=cv.undistortPoints(uv.reshape(-1,1,2),K,D,P=K).reshape(height,width,2)
    paths=[]
    for i in range(16):
        depth=460+(i%4)*47
        angles=np.deg2rad([(-23,15,28,-12)[i%4],(-25,22,10,-17)[(i//2)%4],(-18,4,17,-7,12)[i%5]])
        R=cv.Rodrigues(angles)[0]
        cx,cy=(270,480,660,415,585)[i%5],(160,360,235,315,180,280)[(i*5)%6]
        center=np.float64([(cx-K[0,2])/K[0,0]*depth,(cy-K[1,2])/K[1,1]*depth,depth])
        translation=center-R@ext.mean(axis=0)
        target=cv.projectPoints(ext,angles,translation,K,None)[0].reshape(4,2).astype(np.float32)
        transform=cv.getPerspectiveTransform(corners,target)
        ideal=cv.warpPerspective(texture,transform,(width,height),borderValue=255)
        img=cv.remap(ideal,rays,None,cv.INTER_LINEAR,borderMode=cv.BORDER_CONSTANT,borderValue=255)
        if i==15:
            # 独立设置的坏视图：非平面周期位移，不再来自同一刚性平板。
            img=cv.remap(img,xx,(yy+4.8*np.sin(xx/42)).astype(np.float32),cv.INTER_LINEAR,
                         borderMode=cv.BORDER_CONSTANT,borderValue=255)
        name=folder/f"v-{i+1:02}.png"
        save_image(name,cv.cvtColor(img,cv.COLOR_GRAY2BGR))
        paths.append(name)
    return paths,K,D


def synthetic(folder,kind):
    spec=Board(kind,7 if kind=="chessboard" else 8,5 if kind=="chessboard" else 6,25.,16.)
    paths,K,D=render_views(folder,spec)
    views=detect_views(paths,spec)
    assert all(len(v.uv)>=12 for v in views),[(v.name,len(v.uv)) for v in views]
    try:
        fit([views[0]]*3,["fit"]*3,spec)
    except ValueError as exc:
        assert "平面约束" in str(exc)
    else:
        raise AssertionError("复制同一视图不能补足可观测性")
    roles=roles_for(views)
    before=fit(views,roles,spec)
    worst=max(before["per_view_rms_px"],key=before["per_view_rms_px"].get)
    assert worst==views[-1].name
    roles[-1]="exclude"
    fitted=fit(views,roles,spec)
    estimated,_=calibration_arrays(fitted)
    relative=np.abs(estimated.diagonal()[:2]/K.diagonal()[:2]-1)
    principal=np.linalg.norm(estimated[:2,2]-K[:2,2])
    assert max(relative)<.025 and principal<6,(K,estimated)
    assert fitted["rms_px"]<before["rms_px"]*.65 and fitted["holdout_rms_px"]<.65
    return dict(kind=kind,detected=len(views),training=len(fitted["used_images"]),
                holdout=len(fitted["holdout_per_view_rms_px"]),excluded=worst,
                true_K=K.tolist(),true_distortion=D.tolist(),estimated_K=estimated.tolist(),
                estimated_distortion=fitted["dist_coeffs"],fx_fy_relative_error=relative.tolist(),
                principal_point_error_px=principal,all_fit_rms_px=before["rms_px"],
                excluded_rms_under_refit_px=fitted["excluded_per_view_rms_px"][worst],
                clean_fit_rms_px=fitted["rms_px"],held_out_rms_px=fitted["holdout_rms_px"])


def real(folder):
    ref=json.loads((REAL/"intrinsics.json").read_text(encoding="utf8"))
    names=ref["used_images"]
    paths=[REAL/n for n in names]
    digests={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
    spec=Board("chessboard",*ref["pattern_inner_corners"],ref["square_mm"])
    views=detect_views(paths,spec)
    assert len(views)==18 and all(len(v.uv)==54 and v.size==(1280,720) for v in views)
    held=set(ref["holdout_rms_px_before_final_refit"])
    roles=["holdout" if v.name in held else "fit" for v in views]
    result=fit(views,roles,spec,ref["mode"])
    assert set(result["holdout_per_view_rms_px"])==held and not held.intersection(result["used_images"])
    assert result["holdout_rms_px"]<.35 and result["rms_px"]<.35
    full=fit(views,["fit"]*len(views),spec,ref["mode"])
    K,D=calibration_arrays(result)
    fx_diff=abs(full["camera_matrix"][0][0]-ref["camera_matrix"][0][0])
    assert fx_diff<10
    target=folder/"measured.json"
    target.write_text(json.dumps(result),encoding="utf8")
    proc=Processor("undistort",calibration_file=target)
    src=cv.imdecode(np.fromfile(paths[3],np.uint8),cv.IMREAD_COLOR)
    corrected,info=proc.apply(dict(bgr=src),0)
    direct=cv.undistort(src,K,D)
    diff=np.abs(direct.astype(float)-corrected)
    assert np.mean(diff)<.1 and np.mean(np.abs(src.astype(float)-corrected))>1
    try:
        proc.apply(dict(bgr=np.zeros((480,640,3),np.uint8)),0)
    except ValueError:
        pass
    else:
        raise AssertionError("宽高比改变需要对应模式的标定")
    assert digests=={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
    return dict(source_folder="Pocket3/images/calibration_1796465028312",original_untouched=True,
                source_mode=ref["mode"],board="普通棋盘格 9×6 内角点，25 mm；背景为独立桌码",
                raw_images=18,detected_per_image=54,source_reference_full_K=ref["camera_matrix"],
                source_reference_full_rms_px=ref["rms_px"],original_reference_holdout=ref["holdout_rms_px_before_final_refit"],
                new_full_fit_K=full["camera_matrix"],new_full_fit_rms_px=full["rms_px"],
                independent_fit=result,lab_applied=info,undistortion_mean_abs_difference_to_opencv=diff.mean())


if __name__=="__main__":
    with TemporaryDirectory() as tmp:
        root=Path(tmp)
        report=dict(real=real(root),synthetic=[synthetic(root,k) for k in ("chessboard","charuco")])
    dest=ROOT/"evidence/camera-calibration.json"
    dest.write_text(json.dumps(report,ensure_ascii=False,indent=2,allow_nan=False)+"\n",encoding="utf8")
    print(dest)
