"""在没有 Qt 定时器时，将相同的指令时钟运行到脚本结束。"""
from time import monotonic


def run_to_end(runner, service=lambda:None):
    next_step = None
    while runner.active:
        service()
        runner.poll()
        if not runner.active:
            break
        if runner.until is not None:
            next_step = None
            runner.advance_clock(1)
        elif runner.free_running and runner.session.status=="running":
            now=monotonic()
            dt=runner.session.dt
            if next_step is None:
                next_step=now+dt
            if now>=next_step:
                # A Windows pipe timer can return several physics ticks late.
                # Account for their elapsed time. Discard long stalls before reading more input.
                due=1+int((now-next_step)/dt)
                runner.advance_clock(min(due,max(1,int(.05/dt))))
                next_step+=due*dt
            else:
                runner.pipe.poll(min(next_step-now,.004))
        elif runner.until is None:
            next_step=None
            runner.pipe.poll(.01)
