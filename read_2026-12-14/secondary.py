"""Secondary results of the live formal read (READ_2026-12-14.md section 1), from the committed logs, no network.
Rebuilds the scoreboard with score.py's own build_scoreboard (written to a temporary file, not to scoreboard.json),
then computes the secondary blocks on the formal window (target hours 2026-10-19 .. < 2026-12-14 00:00 UTC) with the
same filter and loss code. Writes secondary.json next to this file. Run from anywhere: python read_2026-12-14/secondary.py"""
import datetime as dt
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
os.chdir(REPO)
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import score  # noqa: E402
from newsvol.features import MAJORS  # noqa: E402
from newsvol.live import FORECASTS, REALIZED, read_jsonl, verify_chain  # noqa: E402
from newsvol.metrics import losses, nw_t  # noqa: E402

score.SCOREBOARD = os.path.join(tempfile.mkdtemp(), "scoreboard_rebuild.json")
now = dt.datetime(2026, 12, 14, 4, 0)
print("chains", verify_chain(FORECASTS), verify_chain(REALIZED))
b = score.build_scoreboard(now)
print("formal_read (local rebuild):", json.dumps(b["formal_read"]))

# rebuild the scored frame exactly as score.build_scoreboard does
fc = {r["target_hour_utc"]: r for r in read_jsonl(FORECASTS) if r.get("mode") == "live"}
rz = {r["target_hour_utc"]: r for r in read_jsonl(REALIZED)}
tm = score.timing()
rows = []
for t, r in sorted(fc.items()):
    T = score.parse(t)
    pushed = tm.get(t)
    on_time = pushed is not None and score.parse(pushed) < T
    z = rz.get(t)
    for p in MAJORS:
        f = r["pairs"].get(p, {})
        y = (z or {}).get("pairs", {}).get(p, {})
        rows.append(dict(target=t, pair=p, on_time=on_time, has_receipt=pushed is not None, status=f.get("status"),
                         variant=f.get("variant"), own_event=f.get("own_event_hour", 0),
                         own_event_next=f.get("own_event_next_hour", 0),
                         model=f.get("f_model_bp"), atr=f.get("f_atr_bp"), sh20=f.get("f_sh20_bp"),
                         y_bp=y.get("range_bp"), valid=y.get("valid", 0), pipconv=y.get("pipconv"),
                         rz_status=(z or {}).get("status"), lag=r.get("features_lag_hours") if isinstance(r.get("features_lag_hours"), int) else None))
df = pd.DataFrame(rows)
df["T"] = pd.to_datetime(df["target"], format="%Y-%m-%dT%H:%M:%SZ")
W = df[(df["T"] >= "2026-10-19") & (df["T"] < "2026-12-14")]
ok = W["on_time"] & (W["valid"] == 1) & W["status"].eq("ok") & W[["model", "atr", "sh20", "y_bp", "pipconv"]].notna().all(axis=1)
sc = W[ok].copy()

# accounting of hours in the formal window
hrs = W.groupby("target").agg(on_time=("on_time", "first"), has_receipt=("has_receipt", "first"),
                               rz=("rz_status", "first"), nvalid=("valid", "sum"))
acc = {
    "forecast_hours_in_window": int(len(hrs)),
    "late_with_receipt": int(((~hrs["on_time"]) & hrs["has_receipt"]).sum()),
    "no_receipt": int((~hrs["has_receipt"]).sum()),
    "realised_ok": int((hrs["rz"] == "ok").sum()),
    "realised_missing_after_72h": int((hrs["rz"] == "missing_after_72h").sum()),
    "realised_not_yet": int(hrs["rz"].isna().sum()),
    "on_time_but_no_valid_pair": int((hrs["on_time"] & (hrs["rz"] == "ok") & (hrs["nvalid"] == 0)).sum()),
    "scored_hours": int(sc["target"].nunique()), "scored_pair_hours": int(len(sc)),
}
# FX-week target hours in the window (store clock Mon 00:00 .. Fri 23:59, store = NY+7)
from newsvol.live import utc_to_store  # noqa: E402
allT = pd.date_range("2026-10-19", "2026-12-13 23:00", freq="h")
fxweek = [t for t in allT if utc_to_store(t.to_pydatetime()).weekday() < 5]
acc["fx_week_hours_in_window"] = len(fxweek)
acc["fx_week_hours_without_forecast"] = len(set(t.strftime("%Y-%m-%dT%H:%M:%SZ") for t in fxweek) - set(hrs.index))
print("accounting:", json.dumps(acc))


def block(s):
    if not len(s):
        return {"n": 0}
    res = {"n": int(len(s)), "hours": int(s["target"].nunique()), "mean_range_pips": float(np.mean(s["y_bp"] * s["pipconv"]))}
    for k in ("model", "atr", "sh20"):
        L = losses(s["y_bp"], s[k], s["pipconv"])
        res[k] = {m: float(np.mean(v)) for m, v in L.items()}
    return res


def dm(s):
    out = {}
    Lm = losses(s["y_bp"], s["model"], s["pipconv"])["mse_log"]
    for k in ("atr", "sh20"):
        d = pd.Series(losses(s["y_bp"], s[k], s["pipconv"])["mse_log"] - Lm, index=s.index)
        w = d.groupby(s["target"].values).mean().sort_index()
        out[k] = {"mean_diff": float(w.mean()), "hac_t_lag24": nw_t(w.values, 24), "n_hours": int(len(w))}
    return out


res = {"accounting": acc, "all": block(sc), "dm_all": dm(sc),
       "release": block(sc[sc["own_event"] == 1]), "release_next": block(sc[sc["own_event_next"] == 1]),
       "per_pair": {p: block(sc[sc["pair"] == p]) for p in MAJORS},
       "per_pair_dm": {p: dm(sc[sc["pair"] == p]) for p in MAJORS},
       "variant_counts": sc["variant"].value_counts(dropna=False).to_dict(),
       "per_week": {}}
sc["week"] = sc["T"].dt.to_period("W-SUN").astype(str)
for wk, s in sc.groupby("week"):
    bb = block(s)
    res["per_week"][wk] = {"hours": bb["hours"], "model": bb["model"]["mse_log"], "sh20": bb["sh20"]["mse_log"],
                           "atr": bb["atr"]["mse_log"]}
with open(os.path.join(HERE, "secondary.json"), "w", encoding="utf-8") as fh:
    json.dump(score._clean(res), fh, indent=1, default=str)
print(json.dumps(score._clean({k: res[k] for k in ("all", "dm_all", "release", "release_next", "variant_counts")}), indent=1, default=str))
print(json.dumps(res["per_week"], indent=1))
