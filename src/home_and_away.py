"""Mode-isolated Home & Away offline Plotly map (US Chicago USD / India Coimbatore INR).

- Excludes ``status = "unverified"`` prices from map verdicts and pins.
- Uses real payer/plan mappings from each US insurer policy (Aetna, Cigna, BCBS PPO).
- Reuses ``evaluate_policy``, ``compare_price_to_benchmark``, and ``compute_verdict``.
- When zero hospitals can be plotted, returns ``points=[]`` and ``figure=None`` so
  the UI hides the empty map chart and shows why hospitals were skipped.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any

import numpy as np
import pandas as pd
import plotly.graph_objects as go

from src.data_store import (
    ELIGIBLE_STATUSES,
    MarketStore,
    compare_price_to_benchmark,
    format_money,
)
from src.rules_engine import evaluate_policy, normalize_claim
from src.verdict import (
    VERDICT_FAIR,
    VERDICT_FLAGGED,
    VERDICT_NO_DATA,
    VERDICT_UMPIRES_CALL,
    VerdictConfig,
    compute_verdict,
)

EARTH_RADIUS_KM = 6371.0088
EARTH_RADIUS_MI = 3958.7613

VERDICT_STYLE = {
    VERDICT_FAIR: {"color": "#166534", "symbol": "circle", "short": "Fair"},
    VERDICT_UMPIRES_CALL: {"color": "#92400e", "symbol": "square", "short": "Call"},
    VERDICT_FLAGGED: {"color": "#991b1b", "symbol": "triangle-up", "short": "Flagged"},
    VERDICT_NO_DATA: {"color": "#52525b", "symbol": "diamond", "short": "No data"},
}


@dataclass(frozen=True)
class MapPoint:
    hospital: str
    locality: str
    latitude: float
    longitude: float
    amount: float
    currency: str
    status: str
    source: str
    date_collected: str
    verdict: str
    coverage_status: str
    price_position: str
    distance_km: float | None
    distance_miles: float | None
    price_diff: float | None
    is_home: bool
    coord_source: str
    coord_date_checked: str


@dataclass(frozen=True)
class SkippedHospital:
    hospital: str
    reason: str


@dataclass(frozen=True)
class HomeAndAwayResult:
    mode: str
    currency: str
    scheme: str
    payer_label: str | None
    plan_label: str | None
    procedure_code: str
    home_hospital: str | None
    home_amount: float | None
    home_verdict: str | None
    points: list[MapPoint]
    skipped: list[SkippedHospital]
    skipped_count: int
    verdict_counts: dict[str, int]
    figure: dict[str, Any] | None


def haversine_km_and_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> tuple[float, float]:
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2.0) ** 2
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return EARTH_RADIUS_KM * c, EARTH_RADIUS_MI * c


def _ring_trace(home_lat: float, home_lon: float, radius_km: float) -> go.Scatter:
    cos_lat = max(0.01, math.cos(math.radians(home_lat)))
    d_lat = radius_km / 111.32
    d_lon = radius_km / (111.32 * cos_lat)
    lats = [home_lat + d_lat * math.sin(math.radians(d)) for d in range(0, 365, 5)]
    lons = [home_lon + d_lon * math.cos(math.radians(d)) for d in range(0, 365, 5)]
    return go.Scatter(
        x=lons, y=lats, mode="lines",
        line={"color": "rgba(24,24,27,0.16)", "width": 1.1, "dash": "dot"},
        hoverinfo="skip", showlegend=False,
    )


def build_home_and_away(
    raw_claim: dict[str, Any],
    *,
    policies: dict[str, dict[str, Any]],
    store: MarketStore,
    config: VerdictConfig | None = None,
) -> HomeAndAwayResult:
    cfg = config or VerdictConfig()
    claim = normalize_claim(raw_claim, mode=store.mode)
    scheme = claim.get("scheme") or next(iter(policies))
    if scheme not in policies:
        raise KeyError(f"Unknown scheme/insurer {scheme!r}")

    pol = policies[scheme]
    code = claim.get("procedure_code") or ("73721" if store.mode == "us" else "RI106")
    home_name = claim.get("hospital")
    cur = store.currency

    mapped_payer = pol.get("price_payer") or scheme if store.mode == "us" else None
    mapped_plan = pol.get("price_plan") if store.mode == "us" else None

    coverage = evaluate_policy(pol, claim, mode=store.mode, _normalized=True)
    h_df = store.load_hospitals_df()
    coord_map: dict[str, dict[str, Any]] = {}
    for row in h_df.to_dict(orient="records"):
        lat = pd.to_numeric(row.get("latitude", ""), errors="coerce")
        lon = pd.to_numeric(row.get("longitude", ""), errors="coerce")
        valid = pd.notna(lat) and pd.notna(lon) and -90 <= float(lat) <= 90 and -180 <= float(lon) <= 180
        coord_map[str(row["hospital"]).strip()] = {
            "valid": valid,
            "lat": float(lat) if valid else None,
            "lon": float(lon) if valid else None,
            "locality": str(row.get("locality", "")),
            "accreditation": str(row.get("accreditation", "NABH")),
            "coord_source": str(row.get("coord_source", "")),
            "coord_date_checked": str(row.get("date_checked", "")),
        }

    all_df = store.get_all_prices_df()
    price_by_hosp: dict[str, dict[str, Any]] = {}
    unverified_hosp_set: set[str] = set()
    if not all_df.empty:
        sub = all_df[(all_df["currency"] == cur) & (all_df["procedure_code"] == code)]
        if store.mode == "us":
            sub = sub[
                (sub["payer"] == mapped_payer)
                & (sub["setting"].str.lower() == (claim.get("setting") or "outpatient").lower())
                & (sub["charge_type"].str.lower() == (claim.get("charge_type") or "facility").lower())
            ]
            if mapped_plan:
                sub = sub[sub["plan"] == mapped_plan]
        else:
            sub = sub[sub["rate_kind"] == "hospital_price"]
            sub = sub[(sub["scheme"] == "All") | (sub["scheme"] == scheme)]

        for row in sub.to_dict(orient="records"):
            h = str(row["hospital"])
            st = str(row["status"]).lower()
            if st not in ELIGIBLE_STATUSES:
                unverified_hosp_set.add(h)
                continue
            rank = {"official": 3, "written_quote": 2, "public_listing": 1}.get(st, 0)
            prev = price_by_hosp.get(h)
            if prev is None or rank > prev["rank"]:
                price_by_hosp[h] = {
                    "amount": float(row["amount"]),
                    "status": st,
                    "source": str(row["source"]),
                    "date_collected": str(row["date_collected"]),
                    "rank": rank,
                }

    bm_cache: dict[str, Any] = {}
    if store.mode == "us":
        bm_cache["default"] = store.get_benchmark(
            procedure_code=code,
            setting=claim.get("setting") or "outpatient",
            charge_type=claim.get("charge_type") or "facility",
            payer=mapped_payer,
            plan=mapped_plan,
            warn_percentile=cfg.warn_percentile,
            flag_percentile=cfg.flag_percentile,
            min_prices=cfg.min_prices,
        )[0]
    else:
        for acc in ("NABH", "Non-NABH"):
            bm_cache[acc] = store.get_benchmark(
                procedure_code=code, accreditation=acc,
                warn_percentile=cfg.warn_percentile, flag_percentile=cfg.flag_percentile,
                min_prices=cfg.min_prices,
            )[0]

    all_names = sorted(set(coord_map.keys()) | set(price_by_hosp.keys()))
    valid_entries: list[dict[str, Any]] = []
    skipped: list[SkippedHospital] = []

    for h in all_names:
        c = coord_map.get(h)
        p = price_by_hosp.get(h)
        reasons = []
        if c is None:
            reasons.append("not in hospitals CSV")
        elif not c["valid"]:
            reasons.append("missing or invalid coordinates")
        if p is None:
            if h in unverified_hosp_set:
                reasons.append("price marked unverified (excluded from verdicts)")
            else:
                lbl = f"{mapped_payer} {mapped_plan}" if mapped_payer else scheme
                reasons.append(f"no eligible flat-dollar price for {lbl} ({code})")
        if reasons:
            skipped.append(SkippedHospital(hospital=h, reason="; ".join(reasons)))
            continue
        valid_entries.append({"hospital": h, **c, **p})

    home_entry = next((e for e in valid_entries if e["hospital"] == home_name), None)
    home_lat = home_entry["lat"] if home_entry else None
    home_lon = home_entry["lon"] if home_entry else None
    home_amt = home_entry["amount"] if home_entry else None

    points: list[MapPoint] = []
    v_counts = {VERDICT_FAIR: 0, VERDICT_UMPIRES_CALL: 0, VERDICT_FLAGGED: 0}

    for e in valid_entries:
        bm = bm_cache["default"] if store.mode == "us" else bm_cache["Non-NABH" if "non" in e["accreditation"].lower() else "NABH"]
        pc = compare_price_to_benchmark(e["amount"], bm)
        verdict, _ = compute_verdict(coverage.status, pc.position)
        v_counts[verdict] = v_counts.get(verdict, 0) + 1
        is_home = e["hospital"] == home_name
        d_km, d_mi = (
            (0.0, 0.0) if is_home else haversine_km_and_miles(home_lat, home_lon, e["lat"], e["lon"])
        ) if (home_lat is not None and home_lon is not None) else (None, None)
        diff = (e["amount"] - home_amt) if home_amt is not None else None
        points.append(
            MapPoint(
                hospital=e["hospital"], locality=e["locality"],
                latitude=e["lat"], longitude=e["lon"],
                amount=round(e["amount"], 2), currency=cur,
                status=e["status"], source=e["source"], date_collected=e["date_collected"],
                verdict=verdict, coverage_status=coverage.status, price_position=pc.position,
                distance_km=round(d_km, 2) if d_km is not None else None,
                distance_miles=round(d_mi, 2) if d_mi is not None else None,
                price_diff=round(diff, 2) if diff is not None else None,
                is_home=is_home, coord_source=e["coord_source"], coord_date_checked=e["coord_date_checked"],
            )
        )

    points.sort(key=lambda x: (not x.is_home, x.amount, x.hospital))
    home_pt = next((p for p in points if p.is_home), None)

    fig_dict: dict[str, Any] | None = None
    if points:
        fig = go.Figure()
        lats = [p.latitude for p in points]
        lons = [p.longitude for p in points]
        center_lat = float(np.mean(lats))
        cos_lat = max(0.01, math.cos(math.radians(center_lat)))
        min_lat, max_lat = min(lats), max(lats)
        min_lon, max_lon = min(lons), max(lons)
        if store.mode == "india":
            min_lat, max_lat = min(min_lat, 10.99), max(max_lat, 11.06)
            min_lon, max_lon = min(min_lon, 76.94), max(max_lon, 77.09)
        lat_pad = max((max_lat - min_lat) * 0.20, 0.02)
        lon_pad = max((max_lon - min_lon) * 0.18, 0.025)

        if home_pt is not None:
            radii_km = (3.0, 6.0, 10.0) if store.mode == "india" else (16.0934, 32.1869)
            labels_r = ("3 km", "6 km", "10 km") if store.mode == "india" else ("10 mi", "20 mi")
            for r_km, r_lbl in zip(radii_km, labels_r):
                fig.add_trace(_ring_trace(home_pt.latitude, home_pt.longitude, r_km))
                fig.add_annotation(
                    x=home_pt.longitude, y=home_pt.latitude + (r_km / 111.32),
                    text=r_lbl, showarrow=False, yshift=7,
                    font={"size": 10, "color": "#71717a", "family": "Cascadia Mono, Consolas, monospace"},
                )

        for verdict in (VERDICT_FAIR, VERDICT_UMPIRES_CALL, VERDICT_FLAGGED):
            grp = [p for p in points if not p.is_home and p.verdict == verdict]
            if not grp:
                continue
            style = VERDICT_STYLE[verdict]
            hovers, labels, positions = [], [], []
            for idx, p in enumerate(grp):
                dist_txt = f"{p.distance_miles:.2f} mi ({p.distance_km:.2f} km)" if (store.mode == "us" and p.distance_miles is not None) else (
                    f"{p.distance_km:.2f} km ({p.distance_miles:.2f} mi)" if p.distance_km is not None else "N/A"
                )
                diff_txt = "N/A" if p.price_diff is None else ("+" if p.price_diff > 0 else "") + f"{format_money(p.price_diff, cur)} vs Home"
                short_name = p.hospital.replace("Advocate ", "Adv. ").replace("Endeavor Health ", "End. ").split(" (")[0]
                hovers.append(
                    f"<b>{p.hospital}</b><br>Verdict: <b>{p.verdict}</b><br>"
                    f"Price: <b>{format_money(p.amount, cur)}</b> ({p.status})<br>"
                    f"Collected: {p.date_collected}<br>Distance: {dist_txt}<br>Diff: {diff_txt}"
                )
                labels.append(f"{short_name} · {style['short']} · {format_money(p.amount, cur)}")
                positions.append(("top center", "bottom center", "top right", "bottom left")[idx % 4])

            fig.add_trace(
                go.Scatter(
                    x=[p.longitude for p in grp], y=[p.latitude for p in grp],
                    mode="markers+text", name=f"{verdict} ({len(grp)})",
                    marker={"size": 12, "color": style["color"], "symbol": style["symbol"], "line": {"color": "#fff", "width": 1.5}},
                    text=labels, textposition=positions,
                    textfont={"size": 9.5, "color": "#18181b"},
                    hovertext=hovers, hovertemplate="%{hovertext}<extra></extra>",
                    customdata=[p.hospital for p in grp],
                )
            )

        if home_pt is not None:
            hs = VERDICT_STYLE[home_pt.verdict]
            short_h = home_pt.hospital.replace("Advocate ", "Adv. ").split(" (")[0]
            fig.add_trace(go.Scatter(
                x=[home_pt.longitude], y=[home_pt.latitude], mode="markers",
                name=f"Home: {short_h}",
                marker={"size": 26, "color": "rgba(30,58,95,0.12)", "line": {"color": "#1e3a5f", "width": 2.2}},
                hoverinfo="skip", showlegend=True,
            ))
            fig.add_trace(go.Scatter(
                x=[home_pt.longitude], y=[home_pt.latitude], mode="markers+text", showlegend=False,
                marker={"size": 15, "color": hs["color"], "symbol": "star", "line": {"color": "#1e3a5f", "width": 1.6}},
                text=[f"HOME · {short_h} · {hs['short']} · {format_money(home_pt.amount, cur)}"],
                textposition="bottom center", textfont={"size": 10.5, "color": "#1e3a5f"},
                hovertext=[
                    (
                        f"<b>HOME · {home_pt.hospital}</b><br>Verdict: <b>{home_pt.verdict}</b><br>"
                        f"Price: <b>{format_money(home_pt.amount, cur)}</b> ({home_pt.status})<br>Collected: {home_pt.date_collected}"
                    )
                ],
                hovertemplate="%{hovertext}<extra></extra>",
                customdata=[home_pt.hospital],
            ))

        title_sub = f"{mapped_payer} {mapped_plan}" if mapped_payer else scheme
        fig.update_layout(
            title={"text": f"{'US (Chicago)' if store.mode == 'us' else 'India (Coimbatore)'} · {title_sub} · {code} ({cur})", "font": {"size": 13.5, "color": "#18181b"}, "x": 0.01},
            template="plotly_white", paper_bgcolor="#ffffff", plot_bgcolor="#fafaf9",
            height=500, margin={"l": 56, "r": 24, "t": 54, "b": 52},
            xaxis={"title": "Longitude", "range": [min_lon - lon_pad, max_lon + lon_pad], "gridcolor": "#eceae4", "tickformat": ".2f", "zeroline": False},
            yaxis={"title": "Latitude", "range": [min_lat - lat_pad, max_lat + lat_pad], "gridcolor": "#eceae4", "tickformat": ".2f", "scaleanchor": "x", "scaleratio": 1.0 / cos_lat, "zeroline": False},
            legend={"orientation": "h", "yanchor": "bottom", "y": 1.01, "xanchor": "right", "x": 1.0},
            hovermode="closest", dragmode="pan",
        )
        fig_dict = fig.to_dict()

    return HomeAndAwayResult(
        mode=store.mode, currency=cur, scheme=scheme,
        payer_label=mapped_payer, plan_label=mapped_plan,
        procedure_code=code, home_hospital=home_name, home_amount=home_amt,
        home_verdict=home_pt.verdict if home_pt else None,
        points=points, skipped=skipped, skipped_count=len(skipped),
        verdict_counts=v_counts, figure=fig_dict,
    )


def serialize_home_and_away(res: HomeAndAwayResult) -> dict[str, Any]:
    return {
        "mode": res.mode,
        "currency": res.currency,
        "scheme": res.scheme,
        "payer_label": res.payer_label,
        "plan_label": res.plan_label,
        "procedure_code": res.procedure_code,
        "home_hospital": res.home_hospital,
        "home_amount": res.home_amount,
        "home_verdict": res.home_verdict,
        "points": [asdict(p) for p in res.points],
        "skipped": [asdict(s) for s in res.skipped],
        "skipped_count": res.skipped_count,
        "verdict_counts": res.verdict_counts,
        "figure": res.figure,
    }
