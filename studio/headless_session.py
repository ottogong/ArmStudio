"""供外部计算程序持有的会话。由 studio.headless 在首次打开工程时导入。"""
from .control import Session


class ComputeSession(Session):
    @property
    def engine(self):
        if self._engine is None:
            raise RuntimeError("只计算会话已关闭，请在 with open_project(...) 的范围内使用现场")
        return self._engine

    @engine.setter
    def engine(self, backend):
        self._engine = backend

    def fork(self):
        return self._fork_as(ComputeSession)

    def close(self):
        if self._engine is None:
            return
        try:
            super().close()
        finally:
            self._engine = None
            self._motion = None
