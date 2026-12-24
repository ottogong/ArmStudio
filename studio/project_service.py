"""工程生命周期。每个候选拥有独立现场，调用方在确认后才切换视图。"""
from copy import deepcopy

from . import robot
from .control import Session
from .example_workspace import ensure_example_workspace
from .project import Project, save_checked


class ProjectService:
    """持有一个工程的现场和最近一次成功保存的清单。所有入口不创建 Qt 窗口。"""
    def __init__(self, project, session=None, *, render=False, writer=save_checked):
        self.project = project
        self.saved = deepcopy(project.data)
        self.render = render
        self.writer = writer
        self.closed = False
        self.session = session if session is not None else Session(project, render=render)
        try:
            self.description = robot.describe(project)
        except BaseException:
            self.close()
            raise

    def __enter__(self):
        self._ready()
        return self

    def __exit__(self, *_):
        self.close()

    def _ready(self):
        if self.closed:
            raise RuntimeError("工程会话已关闭")

    def close(self):
        if not self.closed:
            self.closed = True
            self.session.image_sink = None
            self.session.close()

    @classmethod
    def open(cls, path, *, profile=None, **options):
        return cls(Project.open(ensure_example_workspace(path, profile)), **options)

    @classmethod
    def create(cls, folder, **options):
        return cls(Project.create(folder), **options)

    def _candidate(self, project):
        return ProjectService(project, render=self.render, writer=self.writer)

    def refreshed(self):
        """编辑器在关闭确认期间可能保存脚本并修改同一清单。"""
        self._ready()
        latest = Project.open(self.project.root)
        if latest.data == self.project.data:
            return self
        replacement = self._candidate(latest)
        try:
            self.close()
        except BaseException:
            replacement.close()
            raise
        return replacement

    @property
    def dirty(self):
        return self.project.data != self.saved

    def save(self):
        self._ready()
        self.writer(self.project, self.saved)
        self.saved = deepcopy(self.project.data)

    def save_as(self, folder):
        self._ready()
        return self._candidate(self.project.save_as(folder))

    def export_archive(self, path, **options):
        from .project_archive import export_archive
        self._ready()
        if self.dirty:
            raise ValueError("请先保存工程，再导出归档")
        return export_archive(self.project, path, **options)

    @classmethod
    def restore_archive(cls, source, folder, **options):
        from .project_archive import stage_import
        stage = stage_import(source, folder)
        try:
            result = cls(stage.project, **options)
            try:
                stage.publish()
                return result
            except BaseException:
                result.close()
                raise
        finally:
            stage.close()

    def carry_display(self, source):
        if self.project.root == source.project.root:
            self.session.engine.viewport_rects = source.session.engine.viewport_rects.copy()
            self.session.engine.dead_zone = source.session.engine.dead_zone

    def change(self, edit, *, base_changed=False, persist=True):
        """修改副本，验证并编译，再写回。失败不替换现场、清单或运行状态。"""
        self._ready()
        candidate = Project(self.project.root, deepcopy(self.project.data))
        edit(candidate)
        candidate.validate()
        replacement = self._candidate(candidate)
        try:
            if base_changed and self.session.engine.dead_zone is not None:
                from .planar_motion import PlanarArm
                replacement.carry_display(self)
                arm = PlanarArm(replacement.session.engine)
                replacement.session.engine.dead_zone = self.session.engine.dead_zone.rebind(arm)
            replacement.saved = deepcopy(self.saved)
            if persist:
                replacement.save()
            return replacement
        except BaseException:
            replacement.close()
            raise
