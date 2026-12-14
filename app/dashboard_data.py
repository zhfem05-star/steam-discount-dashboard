"""대시보드 데이터 로딩·변환

- data/의 집계 파일만 읽음 (DB·네트워크 접속 없음)
- 계산은 dbt에서 끝났고, 여기서는 필터·평균·표시 형식만 처리
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
KST = timezone(timedelta(hours=9))

METRICS = ("players", "reviews", "retention")
DISCOUNT_BANDS = ["01-25%", "26-50%", "51-75%", "76-100%"]
SIZE_BANDS = ["S (10-199)", "M (200-999)", "L (1,000+)"]

# 이벤트 파일별 시각 컬럼 (UTC로 읽음)
_TIME_COLUMNS = ("cohort_at", "collected_at", "first_cohort_at", "last_cohort_at")


@dataclass(frozen=True)
class Dataset:
    """대시보드가 쓰는 집계 결과 묶음"""

    meta: dict
    summary: pd.DataFrame
    cohorts: pd.DataFrame
    events: dict[str, pd.DataFrame]
    hourly: pd.DataFrame


def read_csv(path: Path) -> pd.DataFrame:
    """집계 CSV 읽기. 시각 컬럼은 UTC datetime, t/f 컬럼은 bool로 변환

    :param path: CSV 경로
    :return: 데이터프레임 (파일이 비어 있으면 헤더만 있는 프레임)
    :raises FileNotFoundError: 파일이 없을 때 (scripts/export_marts.py 실행 필요)
    """
    if not path.exists():
        raise FileNotFoundError(f"집계 파일 없음: {path.name} (scripts/export_marts.py로 내보내기 필요)")
    df = pd.read_csv(path)
    # psql COPY는 boolean을 t/f로 내보냄 → bool로 변환
    for col in df.columns:
        values = set(df[col].dropna().unique()) if df[col].dtype == object or str(df[col].dtype) == "str" else set()
        if values and values <= {"t", "f"}:
            df[col] = df[col].eq("t")
    for col in _TIME_COLUMNS:
        if col in df.columns:
            df[col] = pd.to_datetime(df[col], utc=True, format="ISO8601")
    return df


def load_dataset(data_dir: Path = DATA_DIR) -> Dataset:
    """data/의 모든 집계 파일 읽기

    :param data_dir: 집계 파일 폴더
    :return: Dataset
    """
    meta = json.loads((data_dir / "meta.json").read_text(encoding="utf-8"))
    return Dataset(
        meta=meta,
        summary=read_csv(data_dir / "segment_summary.csv"),
        cohorts=read_csv(data_dir / "cohort_summary.csv"),
        events={
            "players": read_csv(data_dir / "events_players.csv"),
            "reviews": read_csv(data_dir / "events_reviews.csv"),
            "retention": read_csv(data_dir / "events_retention.csv"),
        },
        hourly=read_csv(data_dir / "event_hourly.csv"),
    )


def fmt_pct(value: float | None, signed: bool = True) -> str:
    """비율(0.123)을 퍼센트 문자열(+12.3%)로. 값이 없으면 '–'"""
    if value is None or pd.isna(value):
        return "–"
    return f"{value * 100:+.1f}%" if signed else f"{value * 100:.1f}%"


def fmt_time(value: str | datetime | None) -> str:
    """UTC 시각을 'YYYY-MM-DD HH:MM UTC (HH:MM KST)'로. 저장·계산은 UTC, 표시만 KST 병기"""
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return "–"
    ts = pd.Timestamp(value)
    ts = ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")
    kst = ts.tz_convert(KST)
    kst_text = kst.strftime("%H:%M") if kst.date() == ts.date() else kst.strftime("%m-%d %H:%M")
    return f"{ts.strftime('%Y-%m-%d %H:%M')} UTC ({kst_text} KST)"


def segment_table(summary: pd.DataFrame, metric: str, segment_type: str) -> pd.DataFrame:
    """지표·구간 종류로 요약 표를 골라 구간 순서대로 정렬

    :param summary: segment_summary 프레임
    :param metric: players / reviews / retention
    :param segment_type: all / discount_band / size_band
    :return: 해당 행만, 구간 순서 정렬
    :raises ValueError: 알 수 없는 지표일 때
    """
    if metric not in METRICS:
        raise ValueError(f"알 수 없는 지표: {metric} (가능: {', '.join(METRICS)})")
    order = {"discount_band": DISCOUNT_BANDS, "size_band": SIZE_BANDS}.get(segment_type, ["all"])
    df = summary[(summary["metric"] == metric) & (summary["segment_type"] == segment_type)].copy()
    df["segment_value"] = pd.Categorical(df["segment_value"], categories=order, ordered=True)
    return df.sort_values("segment_value").reset_index(drop=True)


def average_curve(hourly: pd.DataFrame, min_events: int = 5) -> pd.DataFrame:
    """이벤트를 같은 가중치로 평균한 할인 전후 동접자 지수 곡선

    - 기하평균(로그 평균 후 exp): 지표 정의(로그 변화 평균)와 같은 방식. 지수가 수십 배인 소수 게임이 곡선을 끌어올리지 않게 함
    - 할인군: 오프셋별 player_index / 대조군: 이벤트가 속한 묶음의 대조군 지수
    - 오프셋별 이벤트 수가 min_events 미만이면 제외 (곡선 끝의 소표본 흔들림 방지)

    :param hourly: event_hourly 프레임 (필터 적용 후)
    :param min_events: 오프셋별 최소 이벤트 수
    :return: offset_hours, discount_index, control_index, events 컬럼
    """
    columns = ["offset_hours", "discount_index", "control_index", "events"]
    valid = hourly[(hourly["player_index"] > 0) & (hourly["control_index"] > 0)] if not hourly.empty else hourly
    if valid.empty:
        return pd.DataFrame(columns=columns)
    curve = (
        valid.assign(log_d=np.log(valid["player_index"]), log_c=np.log(valid["control_index"]))
        .groupby("offset_hours")
        .agg(log_d=("log_d", "mean"), log_c=("log_c", "mean"), events=("app_id", "size"))
        .reset_index()
    )
    curve["discount_index"] = np.exp(curve["log_d"])
    curve["control_index"] = np.exp(curve["log_c"])
    return curve.loc[curve["events"] >= min_events, columns].reset_index(drop=True)
