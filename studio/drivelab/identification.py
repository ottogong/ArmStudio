"""Single-mode ring-down identification and amplitude spectra, independent of any simulator."""
from math import atan2, hypot, pi
import numpy as np


MAX_SAMPLES = 100001
_MESSAGES = {
    "ok": ("自由衰减单模态拟合，结果为模型估计", "Single-mode ring-down estimate"),
    "data": ("时间和位置须为等长的一维有限数值，最多 100001 行",
             "Time and position must be matching finite numeric vectors with at most 100001 rows."),
    "short": ("自由衰减至少需要 32 个样本，请延长保持段", "Record at least 32 samples of free decay."),
    "irregular": ("时间必须严格递增且等间隔，单位为秒", "Use strictly increasing, evenly spaced times in seconds."),
    "flat": ("没有可分辨的振动，请检查幅值和传感器分辨率", "No resolved oscillation. Check amplitude and resolution."),
    "frequency": ("未分辨出两个完整周期，请检查衰减段或延长采样", "No two resolved periods. Check the decay segment or record longer."),
    "sampling": ("每周期不足 6 个采样点，请提高采样率", "Use at least six samples per period."),
    "growth": ("振幅在增长，不符合自由衰减假设", "Amplitude grows instead of decaying."),
    "fit": ("单一衰减振动拟合不足，请检查噪声、漂移、外力或多模态叠加",
            "Poor single-mode fit. Check noise, drift, forcing or competing modes."),
    "decay": ("有效衰减不足一周期，无法可靠估计阻尼", "Less than one usable period before the response vanishes."),
}


def identification_message(code, language="zh"):
    return _MESSAGES.get(code, (code, code))[int(language == "en")]


def vector(values):
    data = np.asarray(values)
    if data.ndim != 1 or data.size > MAX_SAMPLES or data.dtype.kind not in "iuf":
        raise ValueError(identification_message("data"))
    result = data.astype(float, copy=False)
    if not np.isfinite(result).all():
        raise ValueError(identification_message("data"))
    return result


def timestep(t):
    if t.size < 2:
        raise ValueError(identification_message("short"))
    diff = np.diff(t)
    dt = float((t[-1]-t[0])/(t.size-1))
    if (not np.isfinite(dt) or dt <= 0 or np.any(diff <= 0)
            or not np.allclose(diff, dt, rtol=1e-5, atol=0.)):
        raise ValueError(identification_message("irregular"))
    return dt


def _flat(position):
    scale = float(np.max(np.abs(position)))
    return np.ptp(position) <= max(1.e-13, 64*np.finfo(float).eps*scale)


def _peak_bin(magnitude):
    """Three-bin log-parabola. Never extrapolate outside a neighboring bin."""
    k = int(np.argmax(magnitude[1:]))+1
    if k == len(magnitude)-1:
        return float(k)
    a, b, c = np.log(np.maximum(magnitude[k-1:k+2], np.finfo(float).tiny))
    curvature = a-2*b+c
    if curvature >= 0:
        return float(k)
    return float(k + np.clip(.5*(a-c)/curvature, -.5, .5))


def spectrum(position, dt):
    """One-sided amplitude in the input's physical unit. No extra gain at DC or Nyquist."""
    data = vector(position)
    if not np.isfinite(dt) or dt <= 0:
        raise ValueError(identification_message("irregular"))
    n = len(data)
    if n < 8:
        return dict(hz=[], amplitude=[], peak_hz=None)
    hz = np.fft.rfftfreq(n, dt)
    wave = np.hanning(n)
    # The same weights remove DC and scale the tone. Subtracting the ordinary
    # mean first can create a large artificial first bin in a short ring-down.
    centered = data-np.average(data, weights=wave)
    amplitude = np.abs(np.fft.rfft(centered*wave))/wave.sum()
    amplitude[1:] *= 2
    if n%2 == 0:
        amplitude[-1] *= .5
    peak = None
    if not _flat(data):
        k = _peak_bin(amplitude)
        if k > 1.5 and k < n/2 and amplitude[1:].max() > 4*np.median(amplitude[1:]):
            peak = float(k/(n*dt))
    return dict(hz=hz.tolist(), amplitude=amplitude.tolist(), peak_hz=peak)


def _result(code, **numbers):
    data = dict(ok=code=="ok", reason_code=code, reason=identification_message(code),
                frequency_hz=None, damping_ratio=None, damped_hz=None, r2=None)
    data.update(numbers)
    return data


def _fit(t, q, w):
    """Variable projection for c + exp(-a*t)*(u*cos(b*t)+v*sin(b*t)).

    Normalize time by an FFT estimate. For each candidate pair (a, b), solve
    offset and phase by linear least squares. Include these columns again in
    the Jacobian to avoid treating unknown phase as known.
    """
    if t.size > 4096:
        # Keep onset samples even when most of the recording has settled.
        indices = np.unique(np.r_[np.arange(1024), np.linspace(0, t.size-1, 3072).astype(int)])
        t, q = t[indices], q[indices]
    x = t*w

    def solve(a, b):
        phase = x*b
        envelope = np.exp(-x*a)
        basis = np.column_stack((np.ones_like(x), envelope*np.cos(phase), envelope*np.sin(phase)))
        coefficients, _, rank, _ = np.linalg.lstsq(basis, q, rcond=None)
        if rank != 3:
            raise np.linalg.LinAlgError()
        residual = q - basis @ coefficients
        return float(np.sum(residual**2)), a, b, basis, coefficients, residual

    best = min((solve(a, 1.) for a in (0., .01, .05, .14, .3)), key=lambda fit: fit[0])
    for _ in range(18):
        cost, a, b, basis, coeff, residual = best
        _, u, v = coeff
        da = -x*(u*basis[:, 1]+v*basis[:, 2])
        db = x*(v*basis[:, 1]-u*basis[:, 2])
        jacobian = np.column_stack((basis, da, db))
        step, _, rank, _ = np.linalg.lstsq(jacobian, residual, rcond=None)
        if rank != 5 or not np.isfinite(step).all():
            raise np.linalg.LinAlgError()
        if max(abs(step[3:])) < 1e-11:
            break
        for fraction in (1., .5, .25, .125, .0625):
            decay = max(0., a+fraction*step[3])
            frequency = b+fraction*step[4]
            if decay <= 1. and .5 < frequency < 1.5:
                trial = solve(decay, frequency)
                if trial[0] < cost:
                    best = trial
                    break
        else:
            break
    return best[1]*w, best[2]*w, best[4]


def identify(t, position):
    """Estimate the equivalent natural frequency and damping of a free, underdamped mode."""
    try:
        t, q = vector(t), vector(position)
    except (ValueError, TypeError, OverflowError):
        return _result("data")
    n = len(t)
    if n != len(q):
        return _result("data")
    if n < 32:
        return _result("short")
    try:
        with np.errstate(over="raise", divide="raise", invalid="raise"):
            dt = timestep(t)
            t = t-t[0]
    except (ValueError, FloatingPointError):
        return _result("irregular")
    if np.max(np.abs(q)) > 1.e150:
        return _result("data")
    if _flat(q):
        return _result("flat")
    center = float(np.mean(q[-n//5:]))
    scale = float(np.max(np.abs(q-center)))
    q = (q-center)/scale
    # The unwindowed spectrum preserves fast decays at the start of the record.
    mag = np.abs(np.fft.rfft(q-q.mean()))
    k = _peak_bin(mag)
    if k < 1.5:
        return _result("frequency")
    if k > n/5.8:
        return _result("sampling")
    try:
        with np.errstate(over="raise", divide="raise", invalid="raise"):
            alpha, omega, coeff = _fit(t, q, 2*pi*k/(n*dt))
            c, u, v = coeff
            fitted = c+np.exp(-alpha*t)*(u*np.cos(omega*t)+v*np.sin(omega*t))
            residual = q-fitted
            r2 = float(1.-np.sum(residual**2)/np.sum((q-q.mean())**2))
    except (np.linalg.LinAlgError, ValueError, OverflowError, ZeroDivisionError, FloatingPointError):
        return _result("fit")
    # Compare equal, whole-cycle windows to avoid labeling a two-period signal
    # as growing simply because its final third contains more extrema.
    if omega > 0 and np.isfinite(omega):
        period = 2*pi/(omega*dt)
        span = min(n//2, max(1, round(max(1, n//3//period)*period)))
        if span >= 6 and np.std(q[-span:]) > 1.35*np.std(q[:span]):
            return _result("growth")
    if not np.isfinite(r2) or r2 < .90:
        return _result("fit", r2=max(0.,r2) if np.isfinite(r2) else None)
    damped = float(omega/(2*pi))
    if damped*(n*dt) < 2-1.e-7:
        return _result("frequency")
    if damped*dt > 1/6+1.e-8:
        return _result("sampling")
    if alpha/damped > -np.log(.02):
        return _result("decay")
    natural = hypot(alpha, omega)
    return _result("ok", frequency_hz=natural/(2*pi), damped_hz=damped,
                   damping_ratio=float(alpha/natural), decay_per_s=float(alpha),
                   equilibrium=float(center+scale*c), initial_amplitude=float(scale*hypot(u,v)),
                   phase_rad=atan2(-v, u), fit_rmse=float(scale*np.sqrt(np.mean(residual**2))),
                   r2=r2, samples=n, dt=dt)
