"""Offline signal checks. The synthetic and MuJoCo evidence have separate provenance."""
import argparse
import csv
import json
from math import isclose, pi
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio import drivelab as lab
from studio.drivelab.signals import analyze, identify, reference, shaper, spectrum


DT = .002
BASE = dict(duration=.801, settle=1.2, amplitude=-.18, profile="smooth", shaper="none",
            frequency=6., damping_ratio=.05, start_hz=.5, end_hz=10.)


def check_commands():
    for profile in lab.PROFILES:
        for method in lab.SHAPERS:
            cfg = dict(BASE, profile=profile, shaper=method)
            ref = reference(cfg, DT, .5)
            t = np.array(ref["t"])
            stop = int(np.searchsorted(t, ref["motion_end"]))
            assert np.allclose(np.diff(t), DT) and t[0] == 0 and t[stop] == ref["motion_end"]
            for key in ("raw", "target", "velocity", "acceleration"):
                assert len(ref[key]) == t.size and np.isfinite(ref[key]).all()
                assert len(set(ref[key][stop:])) == 1
            goal = .5 if profile in ("reverse","chirp") else .32
            assert isclose(ref["target"][-1], goal) and ref["target"][0] == ref["raw"][0] == .5
            assert np.max(np.abs(np.array(ref["target"])-.5)) <= .1800001
            if profile == "step":
                assert isclose(ref["raw"][1], goal) and not any(ref["velocity"]+ref["acceleration"])
            if profile == "reverse":
                assert isclose(min(ref["raw"]), .32)
            if profile == "smooth":
                assert np.all(np.diff(ref["target"]) <= 1.e-12)
            if profile == "chirp":
                assert min(ref["raw"]) < .5 < max(ref["raw"])
                # Fourth-order centered differences avoid confusing truncation with a bad derivative.
                for source, derivative in (("target","velocity"), ("velocity","acceleration")):
                    x = np.asarray(ref[source])
                    estimate = (x[:-4]-8*x[1:-3]+8*x[3:-1]-x[4:])/(12*DT)
                    actual = np.asarray(ref[derivative])[2:-2]
                    assert np.max(np.abs(estimate-actual)) < .0002*np.max(np.abs(actual))
            result = analyze(ref, dict(position=ref["target"]))
            assert result["metrics"]["rmse"] == result["metrics"]["residual_rms"] == 0
            assert result["metrics"]["settling_s"] == 0
            assert result["spectrum"]["peak_hz"] is None
            assert not result["identification"]["ok"]
            json.dumps([ref,result], allow_nan=False)
    too_long = dict(BASE, duration=60., settle=40., shaper="ZVD")
    with np.testing.assert_raises(ValueError):
        reference(too_long, .001, 0.)
    for changes in (dict(profile="unknown"),dict(duration=-1.),dict(shaper="ZV", frequency=250.),
                    dict(profile="chirp", end_hz=250.),dict(settle=-.1),dict(shaper="ZV", damping_ratio=1.)):
        with np.testing.assert_raises(ValueError):
            reference(BASE|changes, DT, 0.)
    ref = reference(BASE, DT, -.2)
    trace = dict(position=np.array(ref["target"])+.01)
    metrics = analyze(ref, trace)["metrics"]
    assert np.isclose(metrics["bias"], .01) and np.isclose(metrics["residual_rms"], .01)
    assert metrics["vibration_rms"] < 1e-12 and metrics["settling_s"] == -1.
    hold = np.array(ref["target"])
    stop = np.searchsorted(ref["t"], ref["motion_end"])
    hold[stop+100] -= .1
    metrics = analyze(ref, dict(position=hold))["metrics"]
    assert np.isclose(metrics["overshoot"], .1) and isclose(metrics["settling_s"], 101*DT)


def check_shaping():
    assert shaper("ZV",10.,0.,DT) == [(0,.5),(25,.5)]
    assert shaper("ZVD",10.,0.,DT) == [(0,.25),(25,.5),(50,.25)]
    for frequency in (5.4, 17., 86.):
        for ratio in (0., .05, .2):
            for kind in ("ZV","ZVD"):
                taps = shaper(kind,frequency,ratio,DT)
                assert all(w > 0 for i,w in taps) and isclose(sum(w for i,w in taps), 1.)
                assert taps[0][0] == 0
                # Test the mode's full complex pole, not just integer tap placement.
                pole = 2*pi*frequency*(-ratio+1j*np.sqrt(1-ratio**2))
                assert abs(sum(w*np.exp(-pole*i*DT) for i,w in taps)) < 1e-12
    def simulated_response(method, actual):
        cfg = dict(BASE, profile="step", shaper=method, frequency=7.7)
        ref = reference(cfg, DT, .15)
        raw = np.diff(ref["target"], prepend=.15)
        t = np.array(ref["t"])
        # Independent closed-form unit step response, summed for every change in reference.
        zeta = cfg["damping_ratio"]
        alpha, wd = 2*pi*actual*zeta, 2*pi*actual*np.sqrt(1-zeta*zeta)
        unit = 1.-np.exp(-alpha*t)*(np.cos(wd*t)+alpha/wd*np.sin(wd*t))
        output = np.full_like(t, .15)
        for index in np.flatnonzero(raw):
            output[index:] += raw[index]*unit[:t.size-index]
        return analyze(ref, dict(position=output))["metrics"]["residual_rms"]
    nominal = {method:simulated_response(method, 7.7) for method in lab.SHAPERS}
    shifted = {method:simulated_response(method, 7.7*1.1) for method in lab.SHAPERS}
    assert nominal["none"] > .001 and max(nominal["ZV"],nominal["ZVD"]) < 1e-12
    assert shifted["ZVD"] < shifted["ZV"] < shifted["none"]
    return dict(nominal=nominal, frequency_plus_10_percent=shifted)


def check_identification():
    for n in (999,1000):
        t = np.arange(n)*DT
        frequency = 23/(n*DT)
        sig = spectrum(2.+.003*np.cos(2*pi*frequency*t), DT)
        assert len(sig["amplitude"]) == len(sig["hz"]) == n//2+1
        assert abs(sig["peak_hz"]-frequency) < .001 and abs(sig["amplitude"][23]-.003) < 1e-7
    assert isclose(spectrum(np.tile([1.,-1.], 500),DT)["amplitude"][-1],1.)
    assert abs(spectrum(np.cos(2*pi*8.63*t),DT)["peak_hz"]-8.63) < .02
    rng = np.random.default_rng(413)
    errors = []
    truth = dict(frequency_hz=8.3,damping_ratio=.052,amplitude=.09,offset=-1.1,noise_sd=.0003,seed=413)
    freq, ratio = truth["frequency_hz"], truth["damping_ratio"]
    alpha = 2*pi*freq*ratio
    wd = 2*pi*freq*np.sqrt(1-ratio**2)
    t = np.arange(1501)*.0015
    for i in range(20):
        y = truth["offset"] + truth["amplitude"]*np.exp(-alpha*t)*np.cos(wd*t+i*.31)
        y += rng.normal(0.,truth["noise_sd"],len(y))
        fit = identify(t+47., y)
        assert fit["ok"] and fit["r2"] > .99, fit
        errors.append([fit["frequency_hz"]-freq, fit["damping_ratio"]-ratio, fit["equilibrium"]-truth["offset"]])
    assert np.all(np.max(np.abs(errors),axis=0)<[.01,.002,.0001])
    with TemporaryDirectory() as tmp:
        csv_path = Path(tmp)/"ringdown.csv"
        with csv_path.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["t", "position"])
            writer.writerows(zip(t+47., y))
        assert lab.identify_csv(csv_path) == fit
    assert identify(t, np.cos(wd*t))["ok"]
    bad = [(t[:10],y[:10]),(t[:-1],y),(t,t*0+1.5),(t,t),(t,np.exp(-t*3)),
           (t,np.exp(.5*t)*np.cos(wd*t)),(t,rng.normal(size=len(t))),
           (t,np.sin(2*pi*200*t)),(t,np.sin(12*pi*t)+np.sin(18*pi*t)),
           (t,np.full_like(t,np.nan)),(t[::-1],y), (np.r_[0.,t[:-1]],y)]
    for time, value in bad:
        result = identify(time, value)
        assert not result["ok"] and result["frequency_hz"] is result["damping_ratio"] is None, result
        assert result["reason"]
        json.dumps(result, allow_nan=False)
    return dict(truth=truth, repeats=len(errors), columns=["frequency_hz","damping_ratio","equilibrium"],
                bias=np.mean(errors, axis=0).tolist(), max_absolute_error=np.max(np.abs(errors),axis=0).tolist(),
                rejected=len(bad))


def compare_dynamic():
    project = ROOT/"examples/V2_J1_J2"
    axis = next(a for a in lab.inspect(project) if a["name"] == "J1")
    cfg = dict(lab.defaults(axis), profile="step", amplitude=.01, kp=100., kd=0.)
    results = {}
    for method in ("none","ZV","ZVD"):
        cfg["shaper"] = method
        outcome = lab.compare(project, cfg, modes=("dynamic",))["modes"]["dynamic"]
        if method == "none":
            fit = outcome["identification"]
            assert fit["ok"], fit
            cfg.update(frequency=fit["frequency_hz"], damping_ratio=fit["damping_ratio"])
        results[method] = outcome["metrics"]
    assert all(results[k]["residual_rms"] < results["none"]["residual_rms"] for k in ("ZV","ZVD"))
    return dict(model="V2_J1_J2", axis="J1", unshaped_fit=fit, metrics=results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--pure", action="store_true", help="skip MuJoCo comparison")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    check_commands()
    data = dict(synthetic_response=check_shaping(), synthetic_fit=check_identification())
    assert "PySide6" not in sys.modules and "mujoco" not in sys.modules
    if not args.pure:
        data["mujoco"] = compare_dynamic()
    assert "PySide6" not in sys.modules
    if args.report:
        with args.report.open("x", encoding="utf8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
    print(json.dumps(data, ensure_ascii=False, allow_nan=False))
    print("PASS input shaping, bounded excitation, spectra, ring-down, CSV and response metrics")
