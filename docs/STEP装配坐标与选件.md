# STEP 装配树、坐标与分件网格

在主窗口选择「模型 → 从 STEP 装配选择分件…」。第一次可用「两支架样件」试验。展开两套支架，分别选取名为 Block 的量块。它们共享一个 12 × 7 × 5 mm 的零件定义，在装配中的位置与方向各不相同。将选中的件指定给相应刚体，预览后再写入工程。[随附 STEP](../assets/import/paired_carriers.step)

选择一个装配组会纳入其可三角化的子件，同时选择父项与子项时每个出现项只输出一次。纯基准线或点可在树中查看。对于一个包含多个实体但未定义子零件的 STEP 形状，树保留 CAD 的这个形状定义，其网格会包含该形状的全部面。当前导入入口使用包含完整几何的单文件 `.step` / `.stp`，外部零件引用需要在 CAD 内合并导出。

| 值 | 含义 |
| --- | --- |
| 出现项 ID | 例如 `1/1/1` 和 `1/2/1`。每次展开引用都保留自己的父级变换。ID 与扫描时的文件 SHA-256 一起使用；改过的文件需要重新扫描。 |
| 零件定义 | 同一个 STEP 定义可在多个地方复用。定义标签、实例名、零件名分别保存，可用出现项 ID 区分重名件。 |
| 坐标 | 统一为 CAD 世界坐标，单位 mm。每个顶点已应用面自身位置及所有祖先的旋转与平移。生成 STL 后办理挂载时只做一次 CAD 到工程的轴向、单位和原点换算。 |
| 颜色 | 返回实例、零件或上级的 sRGB 颜色及透明度。对于面上单独着色的零件会列出面色。每件 STL 在工程中使用一种显示颜色；只有多种面色而无分件色时，采用赋色面数最多的一种。未赋色的 STEP 项没有颜色字段值。 |
| 网格精度 | `linear_mm` 是线偏差，`angular_rad` 是角偏差。解析曲面以给定精度离散，输出二进制 STL 坐标为 float32。 |

## 进程接口

Windows 项目解释器可按下面两步调用。第二步的 `request.json` 使用第一次返回的实际 SHA-256。输出目录需为空，网格路径相对于该目录。

```powershell
.\.venv\Scripts\python.exe -m studio.step_worker scan assets/import/paired_carriers.step scan.json
$scan = Get-Content -Raw -Encoding utf8 scan.json | ConvertFrom-Json
@{sha256=$scan.sha256; ids=@('1/1/1','1/2/1'); linear_mm=0.15; angular_rad=0.35} |
    ConvertTo-Json | Set-Content -Encoding utf8 request.json
.\.venv\Scripts\python.exe -m studio.step_worker tessellate assets/import/paired_carriers.step meshes.json --request request.json --out parts
```

扫描 JSON 按父项优先列出 `nodes`，含 `id`、`parent`、`kind`、`name`、`part_name`、`definition`、`transform`（4×4 齐次矩阵）、`solids`、`faces`、`selectable`、`rgba` 和 `face_colors`。三角化 JSON 的 `meshes` 含出现项 ID、相对 STL 路径、三角数、世界包围盒和颜色。调用方从结果文件读取 JSON。正常成功退出码为 0，输入或几何失败返回非零及中文 `error`；操作系统终止转换进程时可能没有结果文件。桌面窗口为每项任务建独立临时目录并负责回收。

## 验证

- 真实 V1 B125 STEP 含 176 个树项、五个装配组、170 个实体和 3,246 个面。全选产生 170 份网格，共 209,008 个三角形。底座方板在 CAD 世界的 XYZ 尺寸为 100 × 2.5 × 100 mm，和板件标签一致。
- 普通三角化在十个螺钉的周期锥面接缝处漏面。转换器在独立的 B-rep 副本上拆分闭合曲面，用相同公差重新三角化，并核对面积、体积及质心。十件中解析体积的最大改变量小于 1.2 × 10⁻¹¹ mm³；任何曲面仍未取得三角形时，整次转换会报告失败。
- 随附样件的重复支架含两种非共轴旋转。两份量块的 16 个角点与独立矩阵计算逐点吻合。英寸 STEP 单件在输出中测得 12 × 7 × 5 mm。另用两个实例验证红、蓝单独面色与绿色实例覆盖色。
- 中文带空格目录、基准线与实体混选、未知出现项、源摘要改变、损坏输入以及中止子进程均已验证。原版 V1 文件 SHA-256 在转换与中止后保持一致。

缺省命令只使用现场生成的离线几何，附加 `--v1 "整机文件.step"` 可复查原版 170 个实体。[验收程序](../checks/step_geometry.py) · 本机结果 · [Open CASCADE XDE 文档](https://dev.opencascade.org/doc/overview/html/occt_user_guides__xde.html)

```powershell
.\.venv\Scripts\python.exe checks/step_geometry.py
```
