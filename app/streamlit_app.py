"""Steam 할인 효과 대시보드

- data/의 집계 결과만 읽음 (DB·네트워크 접속 없음)
- 화면마다 지표 정의, 표본 수, 데이터 기간, 마지막 갱신 시각 표시
- 문구는 관찰(수치)·해석·한계를 구분. 인과는 '효과 추정'으로 표현

실행: streamlit run app/streamlit_app.py
"""

from __future__ import annotations

import math

import altair as alt
import pandas as pd
import streamlit as st
from dashboard_data import (
    DISCOUNT_BANDS,
    METRICS,
    SIZE_BANDS,
    Dataset,
    average_curve,
    fmt_pct,
    fmt_time,
    load_dataset,
    segment_table,
)
from texts import COMMON_LIMITS, METRIC_INFO, SEGMENT_LABELS

# 참조 팔레트 1번(파랑) = 할인 게임, 중립 회색 = 대조군(비교 기준)
COLOR_DISCOUNT = "#257de0"
COLOR_CONTROL = "#8c8c8c"
GROUP_SCALE = alt.Scale(domain=["할인 게임", "대조군"], range=[COLOR_DISCOUNT, COLOR_CONTROL])

st.set_page_config(page_title="Steam 할인 효과 대시보드", layout="wide")


@st.cache_data
def get_data() -> Dataset:
    """집계 파일 읽기 (세션 간 캐시)"""
    return load_dataset()


def footer(ds: Dataset, metric: str | None = None, events: int | None = None, extra: str = "") -> None:
    """화면 하단 공통 표시: 지표 정의·표본·데이터 기간·갱신 시각

    :param ds: 데이터 묶음
    :param metric: 지표 이름 (있으면 정의·표본 기준 표시)
    :param events: 화면에 쓰인 이벤트 수
    :param extra: 덧붙일 표본 설명
    """
    meta = ds.meta
    lines = []
    if metric:
        info = METRIC_INFO[metric]
        lines.append(f"**정의** {info['definition']}")
        lines.append(f"**표본 기준** {info['sample']}")
    if events is not None:
        lines.append(f"**표본 수** 이벤트 {events:,}건 {extra}".strip())
    lines.append(
        f"**데이터 기간** 매시 동접자 {fmt_time(meta['hourly_first_at'])} ~ {fmt_time(meta['hourly_last_at'])}, "
        f"가격 마지막 스냅샷 {fmt_time(meta['price_last_snapshot_at'])}"
    )
    lines.append(f"**마지막 갱신** {fmt_time(meta['exported_at'])}")
    st.caption("  \n".join(lines))


def overview(ds: Dataset) -> None:
    """요약: 세 지표의 전체 효과 추정과 관찰·해석·한계"""
    st.subheader("할인은 실제로 유저를 데려오는가")
    cols = st.columns(3)
    for col, metric in zip(cols, METRICS, strict=True):
        row = segment_table(ds.summary, metric, "all")
        info = METRIC_INFO[metric]
        with col:
            if row.empty:
                st.metric(info["title"], "표본 없음")
                st.caption("조건을 만족하는 이벤트가 아직 없음. 데이터가 쌓이면 자동 갱신")
                continue
            r = row.iloc[0]
            st.metric(info["title"], fmt_pct(r["effect_pct"]), help=info["definition"])
            st.caption(
                f"95% 신뢰구간 {fmt_pct(r['ci_low_pct'])} ~ {fmt_pct(r['ci_high_pct'])}  \n"
                f"중앙값 {fmt_pct(r['effect_median_pct'])} · 대조군보다 높은 이벤트 {r['positive_share'] * 100:.0f}%  \n"
                f"이벤트 {int(r['events']):,}건 · 묶음 {int(r['cohorts'])}개 · 대조군 평균 {int(r['control_games_avg']):,}개 게임"
            )

    players = segment_table(ds.summary, "players", "all")
    if not players.empty:
        p = players.iloc[0]
        st.markdown("#### 관찰")
        st.markdown(
            f"- 할인을 시작한 게임 {int(p['events'])}건의 할인 후 24시간 평균 동접자는 할인 전보다 "
            f"{fmt_pct(p['discount_change_pct'])}, 같은 기간 할인하지 않은 게임은 {fmt_pct(p['control_change_pct'])} 변함\n"
            f"- 차이(효과 추정)는 {fmt_pct(p['effect_pct'])} "
            f"(95% 신뢰구간 {fmt_pct(p['ci_low_pct'])} ~ {fmt_pct(p['ci_high_pct'])}), "
            f"이벤트의 {p['positive_share'] * 100:.0f}%가 대조군보다 높음\n"
            f"- 평균 {fmt_pct(p['effect_pct'])}, 중앙값 {fmt_pct(p['effect_median_pct'])}"
            + (" → 일부 게임의 큰 상승이 평균을 끌어올림" if p["effect_pct"] > p["effect_median_pct"] else "")
        )
        st.markdown("#### 해석")
        st.markdown(
            "- 할인 시작 직후 동접자는 같은 기간 일반 게임보다 늘어나는 경향이 관찰됨. "
            "다만 효과 크기는 게임마다 차이가 크므로 전형적인 게임에는 중앙값이 더 가까운 기대치\n"
            "- 할인율·규모별 차이는 '구간별 효과' 탭에서 신뢰구간과 함께 확인. 구간 간 신뢰구간이 겹치면 차이를 단정하지 않음"
        )
    st.markdown("#### 한계 (확인할 수 없는 부분)")
    st.markdown("\n".join(f"- {x}" for x in COMMON_LIMITS))
    footer(ds)


def segments(ds: Dataset) -> None:
    """구간별 효과: 지표 × 할인율·규모 구간, 신뢰구간 포함"""
    c1, c2 = st.columns(2)
    metric = c1.selectbox("지표", METRICS, format_func=lambda m: METRIC_INFO[m]["title"])
    segment_type = c2.selectbox("구간", ["discount_band", "size_band"], format_func=SEGMENT_LABELS.get)
    df = segment_table(ds.summary, metric, segment_type)
    if df.empty:
        st.info("조건을 만족하는 이벤트가 아직 없음. 데이터가 쌓이면 자동 갱신")
        footer(ds, metric, 0)
        return

    plot = df.assign(
        segment=df["segment_value"].astype(str),
        effect=df["effect_pct"] * 100,
        low=df["ci_low_pct"] * 100,
        high=df["ci_high_pct"] * 100,
        label=df.apply(lambda r: f"{fmt_pct(r['effect_pct'])} (n={int(r['events'])})", axis=1),
    )
    order = [s for s in (DISCOUNT_BANDS if segment_type == "discount_band" else SIZE_BANDS) if s in set(plot["segment"])]
    y = alt.Y("segment:N", sort=order, title=None)
    tooltip = [
        alt.Tooltip("segment:N", title="구간"),
        alt.Tooltip("effect:Q", title="효과 추정(%)", format="+.1f"),
        alt.Tooltip("low:Q", title="95% CI 하한(%)", format="+.1f"),
        alt.Tooltip("high:Q", title="95% CI 상한(%)", format="+.1f"),
        alt.Tooltip("events:Q", title="이벤트 수"),
    ]
    rule = (
        alt.Chart(plot)
        .mark_rule(strokeWidth=2, color=COLOR_DISCOUNT)
        .encode(
            x=alt.X("low:Q", title="대조군 대비 변화율 (%, 95% 신뢰구간)", axis=alt.Axis(tickCount=8)), x2="high:Q", y=y, tooltip=tooltip
        )
    )
    point = alt.Chart(plot).mark_point(filled=True, size=120, color=COLOR_DISCOUNT).encode(x="effect:Q", y=y, tooltip=tooltip)
    text = alt.Chart(plot).mark_text(align="left", dx=8, dy=-12).encode(x="effect:Q", y=y, text="label:N")
    zero = alt.Chart(pd.DataFrame({"x": [0]})).mark_rule(strokeDash=[4, 4], color=COLOR_CONTROL).encode(x="x:Q")
    st.altair_chart((zero + rule + point + text).properties(height=60 * len(plot) + 40), width="stretch")

    small = plot[plot["is_small_sample"]]
    if not small.empty:
        st.warning(f"표본 10건 미만 구간: {', '.join(small['segment'])} → 해석 주의")
    st.caption("점 = 평균 효과 추정, 선 = 정규근사 95% 신뢰구간. 신뢰구간이 0을 포함하면 대조군과 차이를 단정할 수 없음")

    table = pd.DataFrame(
        {
            "구간": plot["segment"],
            "이벤트": plot["events"],
            "묶음": plot["cohorts"],
            "대조군(평균 게임 수)": plot["control_games_avg"],
            "할인 게임 변화": plot["discount_change_pct"].map(fmt_pct),
            "대조군 변화": plot["control_change_pct"].map(fmt_pct),
            "효과 추정": plot["effect_pct"].map(fmt_pct),
            "95% CI": plot.apply(lambda r: f"{fmt_pct(r['ci_low_pct'])} ~ {fmt_pct(r['ci_high_pct'])}", axis=1),
            "중앙값": plot["effect_median_pct"].map(fmt_pct),
            "대조군보다 높은 비율": plot["positive_share"].map(lambda v: f"{v * 100:.0f}%"),
        }
    )
    st.dataframe(table, hide_index=True, width="stretch")
    st.caption(f"**주의** {METRIC_INFO[metric]['caution']}")
    footer(ds, metric, int(plot["events"].sum()))


def curve(ds: Dataset) -> None:
    """할인 전후 추이: 할인 첫 관측 시점 기준 평균 동접자 지수"""
    events = ds.events["players"][["cohort_at", "app_id", "discount_band", "size_band"]]
    c1, c2 = st.columns(2)
    bands = c1.multiselect("할인율 구간", DISCOUNT_BANDS, default=DISCOUNT_BANDS)
    sizes = c2.multiselect("규모 구간", SIZE_BANDS, default=SIZE_BANDS)
    chosen = events[events["discount_band"].isin(bands) & events["size_band"].isin(sizes)]
    hourly = ds.hourly.merge(chosen, on=["cohort_at", "app_id"])
    avg = average_curve(hourly)
    if avg.empty:
        st.info("선택한 구간에 이벤트가 없음")
        footer(ds, "players", 0)
        return

    long = avg.melt(
        id_vars=["offset_hours", "events"],
        value_vars=["discount_index", "control_index"],
        var_name="group",
        value_name="index",
    )
    long["group"] = long["group"].map({"discount_index": "할인 게임", "control_index": "대조군"})
    windows = pd.DataFrame(
        {
            "start": [-48, -24, 0],
            "end": [-24, 0, 24],
            "name": ["할인 전 창", "시작 시각 불확실", "할인 후 창"],
            "opacity": [0.05, 0.14, 0.05],
        }
    )
    bands_layer = (
        alt.Chart(windows)
        .mark_rect(color=COLOR_CONTROL)
        .encode(x="start:Q", x2="end:Q", opacity=alt.Opacity("opacity:Q", scale=None), tooltip=["name:N"])
    )
    band_text = (
        alt.Chart(windows)
        .mark_text(dy=4, baseline="top", color="gray", fontSize=11)
        .encode(x=alt.X("mid:Q"), y=alt.value(0), text="name:N")
        .transform_calculate(mid="(datum.start + datum.end) / 2")
    )
    lines = (
        alt.Chart(long)
        .mark_line(strokeWidth=2)
        .encode(
            x=alt.X("offset_hours:Q", title="할인 첫 관측 스냅샷 기준 시간 (시간)"),
            y=alt.Y("index:Q", title="동접자 지수 (할인 전 24시간 평균 = 1)", scale=alt.Scale(zero=False)),
            color=alt.Color("group:N", scale=GROUP_SCALE, title=None, legend=alt.Legend(orient="top")),
            tooltip=[
                alt.Tooltip("offset_hours:Q", title="시간"),
                alt.Tooltip("group:N", title="그룹"),
                alt.Tooltip("index:Q", title="지수", format=".3f"),
                alt.Tooltip("events:Q", title="이벤트 수"),
            ],
        )
    )
    st.altair_chart((bands_layer + band_text + lines).properties(height=380), width="stretch")
    st.caption(
        "할인 게임 곡선 = 이벤트별 '동접자 ÷ 할인 전 24시간 평균'의 기하평균 "
        "(지표 정의와 같은 로그 평균. 지수가 수십 배인 소수 게임이 곡선을 끌어올리지 않음). "
        "대조군 = 같은 묶음에서 할인하지 않은 유료 게임의 같은 지수. "
        "가격은 하루 1회 관측이라 회색 진한 구간(직전 관측 ~ 첫 할인 관측) 어디서 할인이 시작됐는지 알 수 없음. "
        "하루 주기 변동은 두 그룹에 함께 나타남. 시간대별 표본이 5건 미만인 지점은 생략"
    )
    with st.expander("표로 보기"):
        st.dataframe(avg.round(3), hide_index=True, width="stretch")
    footer(ds, "players", len(chosen), f"(묶음 {chosen['cohort_at'].nunique()}개)")


def game_detail(ds: Dataset) -> None:
    """게임별: 할인 이벤트 1건의 시간대별 동접자와 지표"""
    events = ds.events["players"].copy()
    events["label"] = (
        events["name"].fillna(events["app_id"].astype(str))
        + " · "
        + events["discount_pct"].astype(str)
        + "% · "
        + events["cohort_at"].dt.strftime("%m-%d")
    )
    events = events.sort_values("pre_avg_players", ascending=False)
    label = st.selectbox("할인 이벤트 (게임 · 할인율 · 할인 첫 관측일, 동접자 많은 순)", events["label"])
    ev = events[events["label"] == label].iloc[0]

    c = st.columns(4)
    c[0].metric("할인 전 24시간 평균", f"{ev['pre_avg_players']:,.0f}명")
    c[1].metric(
        "할인 후 24시간 평균",
        f"{ev['post_avg_players']:,.0f}명",
        fmt_pct(ev["post_avg_players"] / ev["pre_avg_players"] - 1),
    )
    c[2].metric("같은 기간 대조군 변화", fmt_pct(_exp1(ev["control_log_change"])))
    c[3].metric("효과 추정", fmt_pct(_exp1(ev["effect_log"])))

    series = ds.hourly[(ds.hourly["cohort_at"] == ev["cohort_at"]) & (ds.hourly["app_id"] == ev["app_id"])]
    base = alt.Chart(series).encode(
        x=alt.X("offset_hours:Q", title="할인 첫 관측 스냅샷 기준 시간 (시간)"),
    )
    line = base.mark_line(strokeWidth=2, color=COLOR_DISCOUNT).encode(
        y=alt.Y("player_count:Q", title="동접자 (매시)"),
        tooltip=[
            alt.Tooltip("collected_at:T", title="UTC 시각", format="%Y-%m-%d %H:%M"),
            alt.Tooltip("player_count:Q", title="동접자", format=","),
            alt.Tooltip("player_index:Q", title="지수", format=".3f"),
        ],
    )
    uncertain = (
        alt.Chart(series[series["is_uncertain"]])
        .mark_rect(color=COLOR_CONTROL, opacity=0.16)
        .encode(x="min(offset_hours):Q", x2="max(offset_hours):Q")
    )
    st.altair_chart((uncertain + line).properties(height=340), width="stretch")
    st.caption(
        f"{ev['name']} (app_id {ev['app_id']}), 할인 {ev['discount_pct']}% · {ev['size_band']}. "
        f"할인 첫 관측 {fmt_time(ev['cohort_at'])}. 회색 구간 = 할인 시작 시각이 불확실한 구간. "
        f"같은 묶음 대조군 {int(ev['control_games']):,}개 게임"
    )
    footer(ds, "players", len(events))


def _exp1(log_value: float) -> float:
    """로그 변화 → 변화율 (exp(x) − 1)"""
    return math.exp(log_value) - 1


def definitions(ds: Dataset) -> None:
    """지표 정의·데이터 설명"""
    for metric in METRICS:
        info = METRIC_INFO[metric]
        st.markdown(f"#### {info['title']}")
        st.markdown(
            f"- **질문** {info['question']}\n- **정의** {info['definition']}\n"
            f"- **표본 기준** {info['sample']}\n- **주의** {info['caution']}"
        )
    st.markdown("#### 공통 한계")
    st.markdown("\n".join(f"- {x}" for x in COMMON_LIMITS))
    st.markdown("#### 데이터·재현")
    m = ds.meta
    st.markdown(
        f"- 매시 수집 게임 {m['hourly_games']:,}개, 관측된 할인 시작 {m['discount_starts_total']:,}건 "
        f"(전체 게임 기준, 분석 조건 적용 전), 조건을 만족한 할인 종료 {m['discount_ends_total']:,}건\n"
        "- 계산은 dbt 모델(staging → intermediate → marts)에서 수행, 이 앱은 집계 결과 파일만 표시\n"
        "- 신뢰구간: 정규근사 95%. 분석 단계에서 이벤트 부트스트랩(2,000회)으로 교차 확인"
    )
    with st.expander("묶음(할인 첫 관측 스냅샷)별 동접자 효과"):
        cohorts = ds.cohorts.copy()
        st.dataframe(
            pd.DataFrame(
                {
                    "묶음": cohorts["scope"],
                    "이벤트": cohorts["discount_events"],
                    "대조군 게임": cohorts["control_games"],
                    "효과 추정": cohorts["effect_pct"].map(fmt_pct),
                }
            ),
            hide_index=True,
            width="stretch",
        )
    footer(ds)


def main() -> None:
    """페이지 구성"""
    ds = get_data()
    st.title("Steam 할인 효과 대시보드")
    st.caption(
        "한국 Steam 가격·매시 동접자·리뷰 수 수집 데이터로 할인 효과를 대조군과 비교해 추정. "
        f"마지막 갱신 {fmt_time(ds.meta['exported_at'])}"
    )
    tabs = st.tabs(["요약", "구간별 효과", "할인 전후 추이", "게임별", "지표 정의·한계"])
    with tabs[0]:
        overview(ds)
    with tabs[1]:
        segments(ds)
    with tabs[2]:
        curve(ds)
    with tabs[3]:
        game_detail(ds)
    with tabs[4]:
        definitions(ds)


main()
