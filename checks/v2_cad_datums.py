"""从 V2 实际轴承圈、RevC 孔壁、型材端面网格独立测量几何。可选原始 CAD 核对与 Windows 拾取。"""
import argparse
from hashlib import sha256
import json
from math import asin,atan2,cos,degrees,radians,sin
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import mujoco as mj
import numpy as np

APP=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(APP))
from studio.configuration_space import ConfigurationSpace
from studio.control import Session
from studio.example_workspace import copy_template
from studio.v2_layout import Layout,save_variant


def unit(a):
    return a/np.linalg.norm(a)


def base_matrix(angles):
    result=np.eye(3)
    for axis,angle in enumerate(angles):
        i,j=(axis+1)%3,(axis+2)%3
        rotation=np.eye(3)
        rotation[i,i]=rotation[j,j]=cos(angle)
        rotation[i,j]=-sin(angle)
        rotation[j,i]=sin(angle)
        result=result@rotation
    return result


def triangles(engine,data,name):
    m=engine.model
    g=m.geom(name+'_visual').id
    mesh=m.geom_dataid[g]
    v=m.mesh_vert[m.mesh_vertadr[mesh]:m.mesh_vertadr[mesh]+m.mesh_vertnum[mesh]]
    f=m.mesh_face[m.mesh_faceadr[mesh]:m.mesh_faceadr[mesh]+m.mesh_facenum[mesh]]
    return (v@data.geom_xmat[g].reshape(3,3).T+data.geom_xpos[g])[f]


def unique(tri):
    return np.unique(tri.reshape(-1,3).round(8),axis=0)


def circle(xy):
    abk=np.linalg.lstsq(np.column_stack((2*xy,np.ones(len(xy)))),(xy*xy).sum(axis=1),rcond=None)[0]
    return abk[:2],np.sqrt(abk[2]+abk[:2]@abk[:2])


def bearing(tri):
    pts=unique(tri)
    center=pts.mean(axis=0)
    _,_,axes=np.linalg.svd(pts-center,full_matrices=False)
    xy=(pts-center)@axes[:2].T
    heights=(pts-center)@axes[2]
    ring=xy[np.linalg.norm(xy,axis=1)>.016]
    center_xy,radius=circle(ring)
    assert abs(radius-.0185)<2e-7 and abs(np.ptp(heights)-.007)<5e-7
    return center+center_xy@axes[:2]+(heights.max()+heights.min())*.5*axes[2]


def end_face(tri,pivot):
    """Identify the far planar end of the extrusion, using triangles rather than its MJCF site."""
    pts=unique(tri)
    _,_,axes=np.linalg.svd(pts-pts.mean(axis=0),full_matrices=False)
    axis=axes[0]
    if np.dot(pts.mean(axis=0)-pivot,axis)<0:axis=-axis
    normals=np.cross(tri[:,1]-tri[:,0],tri[:,2]-tri[:,0])
    areas=np.linalg.norm(normals,axis=1)
    projection=tri.mean(axis=1)@axis
    cap=(projection>projection.max()-.001) & (abs(normals@axis)>.999*areas)
    assert np.count_nonzero(cap)>80
    axis=unit(normals[cap].sum(axis=0))
    if axis@(pts.mean(axis=0)-pivot)<0:axis=-axis
    extent=pts@axis
    far=pts[extent>extent.max()-2e-6]
    u=unit(np.cross(axis,[0,0,1] if abs(axis[2])<.9 else [0,1,0]))
    v=np.cross(axis,u)
    def middle(direction):
        x=far@direction
        return (x.min()+x.max())*.5
    center=extent.max()*axis+middle(u)*u+middle(v)*v
    inner=float(np.linalg.norm(far-center,axis=1).min())
    assert abs(inner-.0024)<2e-6 and abs(np.ptp(extent)-.200)<2e-6
    return center,axis,inner


def datums(get):
    lower,upper=(bearing(get(f'J1_C-E6805ZZ_{k}')) for k in (1,2))
    eupper,elower=(bearing(get(f'J2_C-E6805ZZ_{k}')) for k in (1,2))
    z=unit(upper-lower)
    ze=unit(eupper-elower)
    assert z@ze>1-1e-10 and abs(np.linalg.norm(upper-lower)-.028)<2e-7
    center,forearm,bore=end_face(get('L2_LCF6_2020_200'),elower)
    _,upper_rail,_=end_face(get('L1_LCF6_2020_200'),lower)
    return lower,z,elower,ze,center,forearm,upper_rail,bore


def revc_seat(tri,lower,z):
    """Fit exposed circles of the Ø37.20 mm seat at its lower/upper cylindrical edges."""
    u=unit(np.cross(z,[1,0,0] if abs(z[0])<.8 else [0,1,0]))
    v=np.cross(z,u)
    p=unique(tri)-lower
    xy=np.column_stack((p@u,p@v))
    r=np.linalg.norm(xy,axis=1)
    diameters=[]; offsets=[]
    for h in (-.0035,.03118):
        ring=xy[(abs(p@z-h)<.00001)&(abs(r-.0186)<.00015)]
        rs=np.linalg.norm(ring,axis=1)
        ring=ring[abs(rs-np.median(rs))<.00001]
        assert len(ring)>55
        c,radius=circle(ring)
        assert np.linalg.norm(c)<1e-6 and abs(radius-.0186)<1e-6
        diameters.append(float(2000*radius)); offsets.append(float(1000*np.linalg.norm(c)))
    return dict(diameters_mm=diameters,axis_offsets_mm=offsets)


def ray_hit(engine,d,point,direction,group=2):
    geom=np.array([-1],dtype=np.int32)
    groups=np.zeros(6,np.uint8);groups[group]=1
    origin=point+.1*direction
    distance=mj.mj_ray(engine.model,d,origin,-direction,groups,True,-1,geom)
    assert distance>=0
    return engine.model.geom(int(geom[0])).name,origin-distance*direction


def check_pose(session,length,angles):
    e=session.engine; m=e.model
    # Pose a fresh MjData. Do not step dynamics or alter the live joint commands.
    d=mj.MjData(m)
    for n,a in zip(('J1','J2'),angles):d.qpos[m.joint(n).qposadr[0]]=radians(a)
    mj.mj_fwdPosition(m,d)
    known=ConfigurationSpace.from_session(session).point(np.radians(angles))['xyz']
    lower,z,elower,ze,center,f,rail,bore=datums(lambda n:triangles(e,d,n))
    anchors=[]
    for n,point,axis in [('J1',lower,z),('J2',elower,ze)]:
        j=m.joint(n).id
        anchors.append(float(1000*np.linalg.norm(np.cross(d.xanchor[j]-point,axis))))
        assert d.xaxis[j]@axis>1-1e-10
    clear=lambda vec:vec-z*np.dot(z,vec)
    shoulder_to_elbow=clear(elower-lower)
    elbow_to_cap=clear(center-elower)
    length_mm=float(1000*np.linalg.norm(shoulder_to_elbow))
    forearm_mm=float(1000*np.linalg.norm(elbow_to_cap))
    mount_rotation=d.xmat[m.body('__studio_mount').id].reshape(3,3)
    base=session.project.data['base']
    R=base_matrix(base['euler'])
    np.testing.assert_allclose(mount_rotation,R,atol=1e-10,rtol=0)
    local_x=R[:,0]
    a,b=np.radians(angles)
    shoulder_from_base=np.asarray(base['pos'])+R@[0,0,.1195]
    elbow_from_base=np.asarray(base['pos'])+R@[length*.001*cos(a),length*.001*sin(a),.1555]
    tip_from_base=np.asarray(base['pos'])+R@[length*.001*cos(a)+.25*cos(a+b),length*.001*sin(a)+.25*sin(a+b),.120]
    transform_error=max(1000*np.linalg.norm(v-w) for v,w in
                        ((shoulder_from_base,lower),(elbow_from_base,elower),(tip_from_base,center)))
    assert transform_error<.0002
    def signed(a,b):return degrees(atan2(z@np.cross(a,b),a@b))
    mesh_angles=[signed(local_x,rail),signed(rail,f)]
    err=float(1000*np.linalg.norm(center-known))
    assert max(anchors)<.0002 and abs(length_mm-length)<.0002 and abs(forearm_mm-250)<.0002
    np.testing.assert_allclose(mesh_angles,angles,atol=.0002,rtol=0)
    assert err<.0002
    seat=revc_seat(triangles(e,d,'B_A01_RevC'),lower,z)
    spacer_mm=1000*(unique(triangles(e,d,'B_outer_ring_spacer_21'))-np.asarray(base['pos']))@z
    np.testing.assert_allclose([spacer_mm.min(),spacer_mm.max()],[123,144],rtol=0,atol=.0002)
    lateral=np.cross(z,f)
    picks=[ray_hit(e,d,center+i*.004*(lateral+z),f) for i in (-1,1)]
    assert all(g=='L2_LCF6_2020_200_visual' for g,_ in picks)
    mid=(picks[0][1]+picks[1][1])*.5
    midpoint_err=float(1000*np.linalg.norm(mid-known))
    center_hit,inside=ray_hit(e,d,center,f)
    depth=float(1000*np.linalg.norm(inside-center))
    assert midpoint_err<.0002 and 'L2_rail_M3x35_2' in center_hit and abs(depth-161.5)<.002
    proxy,proxy_point=ray_hit(e,d,center,f,3)
    assert proxy=='forearm_rail' and np.linalg.norm(proxy_point-center)<1e-6
    return dict(J1_J2_deg=list(angles),measured_angles_deg=mesh_angles,axis_deviation_mm=anchors,
                shoulder_elbow_mm=length_mm,elbow_end_mm=forearm_mm,center_world_mm=(center*1000).tolist(),
                cspace_error_mm=err,material_midpoint_error_mm=midpoint_err,seat=seat,central_bore_mm=bore*2000,
                rotated_base_datum_error_mm=float(transform_error),spacer_base_z_mm=[float(spacer_mm.min()),float(spacer_mm.max())],
                through_center_hit=center_hit,through_center_depth_mm=depth,collision_proxy_hit=proxy)


def cad_source(root):
    """Optional direct provenance check against the received local assembly cache and print STL."""
    from checks.build_v2_j1_j2 import read_stl
    from studio.step_geometry import StepAssembly,_subshapes
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.GeomAbs import GeomAbs_Circle
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopoDS import TopoDS
    def circle_centers(part,radius):
        centers=[]
        for edge in _subshapes(part,TopAbs_EDGE):
            curve=BRepAdaptor_Curve(TopoDS.Edge(edge))
            if curve.GetType()==GeomAbs_Circle and abs(curve.Circle().Radius()-radius)<1e-7:
                centers.append(curve.Circle().Location().Coord())
        assert centers
        return np.unique(np.round(centers,8),axis=0)
    provenance=json.loads((APP/'examples/V2_J1_J2/robot/source.json').read_bytes())
    cad=root/'cad'
    files=[(cad/'Arm500_assembly.step','assembly_sha256'),
           (root/'_work'/('display_'+provenance['assembly_sha256'][:12]+'.npz'),'display_cache_sha256'),
           (cad/'J1_A01_integral_revC'/'A01_base_RevC.stl','RevC_print_STL_sha256')]
    hashes={}
    for path,key in files:
        hashes[path.name]=sha256(path.read_bytes()).hexdigest()
        assert hashes[path.name]==provenance[key],path
    with np.load(files[1][0],allow_pickle=False) as original:
        low,z,elow,ze,end,axis,upper,bore=datums(lambda n:original[n].astype(float)*.001)
    occ=StepAssembly(files[0][0],expected_hash=provenance['assembly_sha256'])
    parts={r['name']:occ.parts[r['id']] for r in occ.records if r['id'] in occ.parts}
    b1=circle_centers(parts['J1_C-E6805ZZ_1'],18.5).mean(axis=0)
    b2=circle_centers(parts['J2_C-E6805ZZ_2'],18.5).mean(axis=0)
    ends=circle_centers(parts['L2_LCF6_2020_200'],2.4)
    exact=max(ends,key=lambda p:np.linalg.norm(p-b2))
    assert len(ends)==2 and abs(np.linalg.norm(ends[0]-ends[1])-200)<2e-7
    hole_path=cad/'J1_A01_integral_revC'/'A01_base_RevC.step'
    revc=StepAssembly(hole_path)
    edges=circle_centers(next(iter(revc.parts.values())),18.6)
    assert np.max(abs(edges[:,:2]))<1e-8 and np.ptp(edges[:,2])>34.5
    hashes[hole_path.name]=revc.manifest['sha256']
    model=Session.load(APP/'examples/V2_J1_J2',render=False)
    with model:
        built=datums(lambda n:triangles(model.engine,model.engine.data,n))
        errors=[float(1000*np.linalg.norm(built[k]-v)) for k,v in [(0,low),(2,elow),(4,end)]]
        assert max(errors)<.0003
        exact_errors=[float(np.linalg.norm(1000*built[k]-v)) for k,v in [(0,b1),(2,b2),(4,exact)]]
        assert max(exact_errors)<.0003
    # The printing STL stands on its own z=0. Its lower bearing center is 114.5 mm
    # from the printed bottom (119.5 mm above the table with the 5 mm riser).
    rev=read_stl(files[2][0].read_bytes())*.001
    seat=revc_seat(rev,np.array([0.,0.,.1145]),np.array([0.,0.,1.]))
    return dict(source_hashes=hashes,STEP_exact_bore_end_world_mm=exact.tolist(),
                STEP_shoulder_elbow_end_vs_compiled_error_mm=exact_errors,
                CAD_display_cache_vs_compiled_error_mm=errors,RevC_STEP_seat_edges_mm=edges.tolist(),RevC_print_seat=seat)


def ui_check(project,images):
    from PySide6 import QtCore as C,QtWidgets as W
    from PySide6.QtTest import QTest
    from studio.experiment_movie import _film_font
    from studio.ui import MainWindow
    app=W.QApplication.instance() or W.QApplication([])
    font=app.font();font.setFamily(_film_font(app));app.setFont(font)
    host=MainWindow(project)
    host.resize(1160,730);host.show();host.workspace.select('observe')
    host.physics_timer.stop()
    try:
        dock=host.show_tool('cspace')
        space=dock.snapshot();dock.show_segments(space,[space.start,space.start],'当前姿态')
        for control in host.overlays:control.setChecked(False)
        tip=np.asarray(dock.frame['xyz'])
        e=host.session.engine
        _,z,_,_,center,axis,_,_=datums(lambda n:triangles(e,e.data,n))
        view=host.viewport;t=view.tools
        forward=-axis
        angles=[degrees(atan2(forward[1],forward[0]))%360,degrees(asin(forward[2]))]
        QTest.qWait(240)
        t.phase.stop();view.azimuth,view.elevation=angles
        view.distance=.063;view.center=list(map(float,center));view.dirty=True;host._display()
        assert t.frame.forward@forward>.99999,(t.frame.forward,forward,angles,t.snapshot())
        # While paused, the cached chart ghost must disappear on entering the ruler.
        scene=e._renderer.scene
        assert dock.overlay() and not view.dirty
        with_preview=int(scene.ngeom)
        t._populate();ruler=next(a for a in t.menu.actions() if a.objectName()=='surfaceRuler')
        ruler.trigger();host._display()
        measured=int(scene.ngeom)
        assert not dock.overlay() and measured<with_preview,(with_preview,measured)
        def pick(pos):
            x,y=t.frame.project(pos)
            pixel=C.QPoint(round(x*view.width()),round(y*view.height()))
            QTest.mouseClick(view,C.Qt.LeftButton,pos=pixel)
            p=t.points[-1]
            return p.geom_name,t.frame.world(p)
        inside,far=pick(center)
        assert 'rail_M3x35_2' in inside and '世界 XYZ' in t.text
        t.clear()
        diagonal=.004*(np.cross(z,axis)+z)
        ga,A=pick(center-diagonal);gb,B=pick(center+diagonal)
        mid=(A+B)*.5
        error=float(np.linalg.norm(mid-tip)*1000)
        assert ga==gb=='L2_LCF6_2020_200_visual' and error<.15 and '两点中点' in t.text
        if images:
            assert host.grab().save(str(images))
        readout=t.text
        ruler.trigger();host._display()
        assert dock.overlay() and int(scene.ngeom)==with_preview
        assert host.session.clock==0 and host.session.command_timestamp is None
        return dict(platform=app.platformName(),scale=host.devicePixelRatioF(),length_mm=320,
                    base_euler_deg=np.degrees(project.data['base']['euler']).tolist(),
                    cspace_world_mm=(tip*1000).tolist(),click_A_B_mm=[(v*1000).tolist() for v in (A,B)],
                    click_midpoint_world_mm=(mid*1000).tolist(),midpoint_error_mm=error,
                    center_pixel_hit=inside,center_pixel_depth_mm=float(1000*np.linalg.norm(far-center)),
                    readout=readout,geoms_preview=with_preview,geoms_measuring=measured,
                    geoms_restored=int(scene.ngeom),live_time_s=host.session.clock)
    finally:host.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cad',type=Path,help='可选 Arm500_R2 资料目录，额外核对原始 STEP/显示缓存/RevC 打印网格')
    parser.add_argument('--window',action='store_true');parser.add_argument('--image',type=Path)
    parser.add_argument('--report',type=Path)
    args=parser.parse_args()
    with TemporaryDirectory(prefix='arm-cad-datums-') as tmp:
        folder=Path(tmp);os.environ['ARMSTUDIO_SETTINGS_DIR']=str(folder/'个人设置')
        original=copy_template(APP/'examples/V2_J1_J2',folder/'原装 V2')
        rows={}
        for length,angles in ((300,(0,0,0)),(290,(0,0,45)),(310,(8,-12,0)),(320,(9,-14,36))):
            p=save_variant(original,Layout(length,(25,-130,5)),folder/f'孔距 {length}') if length!=300 else original
            p.data['base']['euler']=np.radians(angles).tolist();p.save()
            with Session(p,render=False) as s:
                assert not s.engine.render_enabled and s.engine._renderer is None
                rows[length]=[check_pose(s,length,pose) for pose in ((30,95),(46,95),(30,118))]
        measurements=[v for values in rows.values() for v in values]
        report=dict(lengths_mm=list(rows),base_euler_order='local XYZ',snapshots=rows,hardware=False,
                    headless_poses=len(measurements),max_cspace_to_end_face_mm=max(v['cspace_error_mm'] for v in measurements),
                    max_rotated_base_datum_error_mm=max(v['rotated_base_datum_error_mm'] for v in measurements),
                    max_axis_offset_mm=max(max(v['axis_deviation_mm']) for v in measurements),
                    source=cad_source(args.cad) if args.cad else None)
        if args.window:report['native_window']=ui_check(p,args.image)
        else:assert 'PySide6.QtWidgets' not in sys.modules
    out=json.dumps(report,ensure_ascii=False,indent=2)
    if args.report:args.report.write_text(out+'\n',encoding='utf8')
    print(out)
