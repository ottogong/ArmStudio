"""在双相机教学台架中，用一组图像检查固定和随臂移动的相机。"""
from studio.multiview import inspect_pixel

arm.set_target("shoulder", -.38)
arm.set_target("elbow", -.16)
arm.wait(.25)
group = arm.capture_set(["overhead", "link_cam"], depth=True, frames=["site:tip", "camera:link_cam"])
print("末端世界位置 (m)", group["poses"].pose("site:tip")["pos"])
for name, frame in group["frames"].items():
    print(name, frame["time"], frame["bgr"].shape, frame["T_world_camera"][2][3])
    arm.show_image(name, frame["bgr"])

color = group["frames"]["overhead"]["bgr"].astype("int16")
blue, green, red = color[:,:,0], color[:,:,1], color[:,:,2]
y, x = ((blue > green+35) & (red > green+35)).nonzero()
if len(x):
    point = inspect_pixel(group, "overhead", "link_cam", (int(x.mean()), int(y.mean())))
    print("品红标记板", point.status, "另一相机像素", point.target_pixel, "深度差 m", point.residual_m)
