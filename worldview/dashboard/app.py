"""Worldview AI dashboard (Streamlit). Read-only: it never changes the database.

Start it with:  python -m worldview dashboard     (opens http://localhost:8501, this computer only)
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import streamlit as st

from worldview.config import load_config
from worldview.dashboard import data
from worldview.db.session import make_engine, make_session_factory

st.set_page_config(page_title="Worldview AI", page_icon="🌐", layout="wide")


@st.cache_resource
def _setup():
    cfg = load_config(os.getenv("WORLDVIEW_CONFIG_DIR") or None)
    factory = make_session_factory(make_engine(cfg))
    try:
        tz = ZoneInfo(cfg.settings["app"].get("timezone") or "UTC")
    except Exception:            # Windows without the tzdata package
        tz = timezone.utc
    feeds = {"complete_keys": {s.key for s in cfg.sources if s.snippet_complete},
             "newsletter_keys": {s.key for s in cfg.sources if s.newsletter_feed}}
    return cfg, factory, tz, feeds


cfg, factory, TZ, FEEDS = _setup()


def when(dt: datetime | None, estimated: bool = False) -> str:
    if dt is None:
        return "date unknown"
    txt = dt.astimezone(TZ).strftime("%d %b %Y, %H:%M")
    return ("~" + txt) if estimated else txt


def ago(dt: datetime | None) -> str:
    if dt is None:
        return "never"
    mins = int((datetime.now(timezone.utc) - dt).total_seconds() // 60)
    if mins < 60:
        return f"{mins} min ago"
    if mins < 48 * 60:
        return f"{mins // 60} h ago"
    return f"{mins // 1440} days ago"


def show_topic(topic_id: int) -> None:
    with factory() as s:
        d = data.topic_detail(s, topic_id, **FEEDS)
    if d is None:
        st.warning(f"Topic {topic_id} not found.")
        return
    t = d.topic
    st.subheader(t.title)
    st.caption(f"Topic #{t.id} · {t.category or 'no category'} · at least {t.source_count} feeds, "
               f"{t.article_count} articles · first {when(t.first_seen)} · latest {when(t.last_seen)}")
    b = d.brief
    if b is None:
        st.info("No brief yet. Briefs are built for topics covered by at least 2 feeds.")
    elif b.stale:
        st.warning("This brief is out of date (the topic changed since it was built). "
                   "It will be rebuilt on the next collection run.")
    else:
        st.error("INTERNAL RESEARCH ONLY. Quotes publishers' feed text: do not publish or forward.", icon="🔒")
        if b.when:
            st.write(b.when)
        if b.where:
            st.write(f"Countries mentioned: {b.where}")
        for label, text, source in b.statements:
            if source:
                st.markdown(f"**{label}** · *{source}*  \n{text}")
            else:
                st.markdown(f"**{label}**  \n{text}")
    st.markdown("**Articles**")
    for a in d.articles:
        link = f"[{a.title}]({a.link})" if a.link else f"{a.title} *(link withheld: contains personal data)*"
        st.markdown(f"- {link}  \n  {a.source} · {when(a.published_at, a.date_estimated)}")


def page_overview() -> None:
    with factory() as s:
        o = data.overview(s)
        cats = data.categories(s)
        counts = data.category_counts(s, days=7)
        daily = data.daily_counts(s, days=14)
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Articles, last 24 h", o.articles_24h)
    c2.metric("Current topics", o.topics_active)
    c3.metric("Active feeds", o.sources_active, delta=f"{o.sources_failing} failing" if o.sources_failing else None,
              delta_color="inverse")
    c4.metric("Last collection", ago(o.last_collection))
    if o.last_collection and (datetime.now(timezone.utc) - o.last_collection).total_seconds() > 3 * 3600:
        st.warning("No collection in the last 3 hours. Check that the laptop schedule is running.")

    st.markdown("### Top topics")
    cat_key = st.selectbox("Category", [None] + [k for k, _ in cats],
                           format_func=lambda k: "All five categories" if k is None else dict(cats)[k])
    col_a, col_b = st.columns([3, 1])
    search = col_a.text_input("Search topic titles", "")
    multi = col_b.checkbox("Only stories with 2+ feeds", value=False)
    with factory() as s:
        rows = data.top_topics(s, cat_key, limit=25, min_sources=2 if multi else 1, search=search or None)
    if not rows:
        st.info("No current topics match. Topics appear after a collection run.")
    for r in rows:
        with st.expander(f"{r.title}  ·  {r.source_count} feeds · {r.category or ''}"):
            show_topic(r.id)

    st.markdown("### Coverage")
    l, r = st.columns(2)
    with l:
        st.caption("Articles per category, last 7 days (an article can have several)")
        if counts:
            st.bar_chart({n: c for n, c in counts}, horizontal=True)
    with r:
        st.caption("Articles per day by publication date, last 14 days")
        st.bar_chart({d.strftime("%d %b"): n for d, n in daily})


def page_trends() -> None:
    term_type = st.radio("Show", ["keyword", "category", "country"], horizontal=True,
                         format_func=lambda x: {"keyword": "Keywords", "category": "Categories",
                                                "country": "Countries"}[x])
    with factory() as s:
        tr = data.trends(s, term_type)
    st.caption(f"Day shown: {tr.day:%d %b %Y} (last full day, UTC). Counts are distinct feeds, not articles.")
    if not tr.ready:
        st.info(f"Building baseline: {tr.full_days} of {tr.needed_days} days of regular collection so far, so "
                f"there are no 'unusual' scores yet. Showing the most covered terms instead.")
    if not tr.rows:
        st.write("No trend data for this day yet.")
        return
    table = [{"Term": r.term, "Feeds": r.count,
              **({"7-day average": round(r.baseline or 0, 1), "Unusual score": round(r.score or 0, 2)}
                 if tr.ready else {})} for r in tr.rows]
    st.dataframe(table, hide_index=True, use_container_width=True)


def page_latest() -> None:
    with factory() as s:
        cats = data.categories(s)
    c1, c2 = st.columns([1, 2])
    cat_key = c1.selectbox("Category", [None] + [k for k, _ in cats],
                           format_func=lambda k: "All" if k is None else dict(cats)[k], key="latest_cat")
    search = c2.text_input("Search headlines", "", key="latest_search")
    with factory() as s:
        rows = data.latest_articles(s, 100, cat_key, search or None)
    for a in rows:
        link = f"[{a.title}]({a.link})" if a.link else a.title
        st.markdown(f"- {link}  \n  {a.source} · {when(a.published_at, a.date_estimated)}")


def page_sources() -> None:
    with factory() as s:
        rows = data.source_health(s)
    st.caption("Feeds with 3 or more failures in a row are listed first.")
    st.dataframe([{"Feed": r.name, "On": "yes" if r.enabled else "no", "Licence": r.licence,
                   "Articles": r.articles, "Failures in a row": r.failures,
                   "Last success": ago(r.last_success), "Last status": (r.last_status or "")[:80]}
                  for r in rows], hide_index=True, use_container_width=True)


PAGES = {"Overview": page_overview, "Trends": page_trends, "Latest articles": page_latest,
         "Feed health": page_sources}

st.sidebar.title("🌐 Worldview AI")
choice = st.sidebar.radio("Page", list(PAGES))
st.sidebar.caption("Reads the local database only. Briefs are internal research, not for publishing.")
if st.sidebar.button("Refresh"):
    st.rerun()
PAGES[choice]()
