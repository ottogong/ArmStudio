"""R2 RGB-D 夹运：先粗移，再根据重新看见的方块中心修正剩余行程。"""
from math import acos, atan2, cos, degrees, pi, sin

import cv2 as cv
import numpy as np

from studio.vision import colored_tops, deproject, draw_tops


def observe():
    frame = arm.capture("overhead", depth=True)
    valid = []
    for face in colored_tops(frame):
        if not all(.046 <= length <= .053 for length in face["sides_m"]):
            continue
        uv = np.array(face["outline_px"],dtype=np.int32)
        plane = deproject(frame,uv,frame["depth"][uv[:,1],uv[:,0]])[:,:2]
        plane = np.ascontiguousarray(plane,dtype=np.float32)
        rect = cv.minAreaRect(plane)
        fill = cv.contourArea(plane)/(rect[1][0]*rect[1][1])
        if fill < .90:
            continue
        # 正方形四边等价。取最接近世界 X 的一条作为开合轴。
        corners = cv.boxPoints(rect)
        dx,dy = corners[1]-corners[0]
        yaw = (atan2(dy,dx) + pi/4) % (pi/2) - pi/4
        valid.append((face,yaw,fill))
    arm.show_image("R2 视觉夹运 · 顶面",draw_tops(frame,[o[0] for o in valid]))
    if len(valid)!=1:
        raise RuntimeError(f"视觉退出：需要一个可完整测量的橙色 50 mm 顶面，本帧合格候选 {len(valid)}")
    face,yaw,fill = valid[0]
    xy = np.array(face["world_m"][:2])
    print(f"RGB-D  {frame['time']:.2f} s  中心 ({xy[0]*1000:.1f}, {xy[1]*1000:.1f}) mm，"
          f"边方向 {degrees(yaw):.1f}°，可见轮廓填充率 {fill:.2f}")
    return xy,yaw


def pose(xy, yaw, joints):
    x,y = xy
    dy = y+.15
    cc = (x*x+dy*dy-.18)/.18
    if abs(cc)>1:
        raise ValueError("运动退出：视觉位置超出 R2 双 300 mm 锁紧档可达范围")
    elbow = acos(cc)
    shoulder = atan2(dy,x)-elbow/2
    angles = dict(J1=shoulder,J2=elbow,J3=yaw-shoulder-elbow)
    for name,value in angles.items():
        if not joints[name]["minimum"] <= value <= joints[name]["maximum"]:
            raise ValueError(f"运动退出：视觉路径超过 {name} 限位")
    return angles


def pads():
    return {k for c in arm.contacts() if "cube" in (c["a"],c["b"])
            for k in (c["a"],c["b"]) if k in ("left_pad","right_pad")}


def transfer(center, yaw, command):
    joints = arm.joints()
    jaw = joints["jaw"]
    out = np.array([-sin(yaw),cos(yaw)])
    # 所有路点先核对关节行程。松开时方块可能与末端存在相对滑移。
    approach, grasp, carried, away = [pose(p,yaw,joints) for p in
        (center+.078*out,center,center+command,center+command+.098*out)]
    arm.trajectory([(.95,dict(approach,jaw=jaw["maximum"]))])
    arm.trajectory([(1.15,grasp)])
    arm.wait(.24)
    arm.trajectory([(.48,{"jaw":jaw["minimum"]})])
    arm.wait(.28)
    closed = arm.joints()["jaw"]["value"]
    if len(pads())!=2 or not jaw["minimum"]+.0003 < closed < jaw["maximum"]-.0003:
        arm.trajectory([(.48,{"jaw":jaw["maximum"]})])
        raise RuntimeError("接触退出：双指接触或主滑轨受阻位置不符合夹持条件")
    print(f"双指接触，主滑轨反馈 {closed*1000:.2f} mm，开始输送")
    arm.trajectory([(1.30,carried)])
    arm.wait(.24)
    if len(pads())!=2:
        arm.trajectory([(.48,{"jaw":jaw["maximum"]})])
        raise RuntimeError("接触退出：输送结束前有一侧指垫脱离")
    print("输送完成，张开退让复测")
    arm.trajectory([(.45,{"jaw":jaw["maximum"]})])
    if pads():
        raise RuntimeError("接触退出：指垫张开后仍接触方块")
    arm.trajectory([(1.10,away)])
    arm.wait(.25)


arm.reset()
arm.wait(.20)
center, yaw = observe()
origin = center.copy()
goal = origin+np.array([0.,.050])
gain = 1.
observations = [(center.tolist(),yaw)]
commands = []
for cycle in range(3):
    error = goal-center
    # 初程只走 32 mm。后续使用上一程实际位移估计沿桌面的传递比例。
    length = np.linalg.norm(error)
    command = error/length * min(.032,gain*length)
    commands.append(command.tolist())
    print(f"第 {cycle+1} 程  视觉余差 {length*1000:.1f} mm，指令 {np.linalg.norm(command)*1000:.1f} mm")
    transfer(center,yaw,command)
    previous = center
    center,yaw = observe()
    observations.append((center.tolist(),yaw))
    residual = np.linalg.norm(goal-center)
    if residual<=.002:
        print(f"退让复测：目标余差 {residual*1000:.2f} mm 已进入 2 mm 容差，停止重抓，等待最终静置复测")
        break
    along = float((center-previous) @ command / (command @ command))
    if along < .35:
        raise RuntimeError("视觉退出：本程实际运动不足，检查夹持与遮挡")
    gain = float(np.clip(1/along,1.,1.25))
    correction = (goal-center)*1000
    print(f"需要重抓：沿指令实际走到 {along*100:.1f}%，方块到目标还差 "
          f"X {correction[0]:+.2f}、Y {correction[1]:+.2f} mm。"
          f"按本帧中心重新对准，下一程按 {gain:.2f} 倍余差给定行程")
else:
    raise RuntimeError(f"视觉退出：三程后目标余差仍为 {residual*1000:.1f} mm")
arm.wait(.30)
rest,yaw = observe()
observations.append((rest.tolist(),yaw))
if np.linalg.norm(rest-center)>.001 or np.linalg.norm(rest-goal)>.002:
    raise RuntimeError("释放复测未通过：方块仍在移动或已超出目标范围")
print(f"视觉复测成功  位移 {(rest[1]-origin[1])*1000:.2f} mm，目标余差 {np.linalg.norm(rest-goal)*1000:.2f} mm")
