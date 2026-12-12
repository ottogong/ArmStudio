from pathlib import Path
from studio.plane_registration import load_reference
from studio.plane_world import load_world, robot_id

folder = Path(arm.project_dir()) / "vision"
image, plane = load_reference(next((folder / "planes").glob("*.json")))
world = load_world(next((folder / "world").glob("*.json")), plane, robot_id(arm))
pixel = plane.pixels([[45., 30.]])
point = world.xyz_mm(plane.xy_mm(pixel), world_z_offset_mm=24.4)
print("棋盘中央像素", pixel.round(2).tolist(), "规划 TCP 世界毫米", point.round(2).tolist())
