"""Streamlit 1.68.0 • Run with streamlit run app/streamlit_app.py."""

import json
import sqlite3
import tempfile
from pathlib import Path
from datetime import date, datetime, timezone

import altair as alt
from collections import Counter
from decimal import Decimal
import pandas as pd
import streamlit as st

st.set_page_config(page_title="ClaimCheck", layout="wide")
ROOT = Path(__file__).resolve().parents[1] / "results"
USER = "Test User"
STAGES = ["New", "In review", "Waiting for provider", "Escalated", "Review documented"]
COLORS = dict(zip(STAGES, ["gray", "blue", "orange", "violet", "green"]))
ISSUES = {
    "date_outside_coverage": "Coverage dates",
    "invoice_form_mismatch": "Amount mismatch",
    "identity_mismatch": "Member mismatch",
    "line_total_error": "Invoice arithmetic",
    "limit_exceeded": "Plan limit",
    "excluded_service": "Excluded service",
    "missing_field": "Missing information",
    "unmet_condition": "Unmet condition",
}
CONFIGS = {
    "rag": "RAG Top 5",
    "full_rulebook": "Full rulebook",
    "rag_top2": "RAG Top 2",
    "baseline": "Baseline",
}
S = st.session_state
for key, default in {"case": None, "page": 0, "filters": {}}.items():
    S.setdefault(key, default)


@st.cache_resource
def workspace():
    # One isolated training log per running demo server, outside the repository.
    path = Path(tempfile.mkdtemp(prefix="claimcheck-notes-")) / "actions.db"
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE actions (claim TEXT, time TEXT, reviewer TEXT, status TEXT, note TEXT)"
        )
    return path


@st.cache_data(show_spinner=False)
def load(path, version):
    return [
        json.loads(x) for x in path.read_text(encoding="utf8").splitlines() if x.strip()
    ]


def records(split, name):
    path = ROOT / split / (name + ".jsonl")
    return load(path, path.stat().st_mtime_ns) if path.exists() else []


def index(split, name):
    return {r["claim_id"]: r for r in records(split, name)}


def value(obj, key):
    v = (obj.get(key) or {}).get("value")
    return str(v) if v is not None else "—"


def amount(s):
    try:
        return f"${float(s):,.2f}"
    except (ValueError, TypeError):
        return "—"


def pretty(s):
    return str(s or "Unknown").replace("_", " ").capitalize()


def number(cid):
    return "CLM-" + cid.split("_")[-1]


def flag(r):
    return r["label"] == "NEEDS_REVIEW"


def reason(f):
    return ISSUES.get(f["fault_type"], pretty(f["fault_type"]))


def view_table(data):
    st.dataframe(pd.DataFrame(data), hide_index=True, width="stretch")


def csv_download(label, rows, filename):
    frame = pd.DataFrame(rows)
    for col in frame.columns:
        frame[col] = frame[col].map(
            lambda x: (
                "'" + x
                if isinstance(x, str) and x.lstrip().startswith(("=", "+", "-", "@"))
                else x
            )
        )
    st.download_button(
        label,
        frame.to_csv(index=False).encode("utf-8-sig"),
        filename,
        "text/csv",
        on_click="ignore",
    )


def history(entries):
    if not entries:
        st.caption("No actions recorded yet.")
    for item in entries:
        st.markdown(f"**{number(item['claim'])} · {item['status']}**")
        st.caption(item["reviewer"] + " · " + item["time"])
        st.text(item["note"])


with sqlite3.connect(workspace()) as db:
    db.row_factory = sqlite3.Row
    events = [dict(x) for x in db.execute("SELECT * FROM actions ORDER BY rowid DESC")]
latest = {x["claim"]: x["status"] for x in reversed(events)}


def status(cid):
    return latest.get(cid, "New")


docs = index("test", "extraction")
claims = index("test", "rag")
if not claims or not claims.keys() <= docs.keys():
    st.error(
        "The queue needs matching test predictions and extractions in results/test."
    )
    st.stop()


def move(cid=None):
    S.case = cid


def signals(r):
    labels = list(dict.fromkeys(reason(x) for x in r["findings"]))
    if r["unverified_fields"]:
        labels.append("Unverified fields")
    if any(x.get("citation_valid") is False for x in r["judgments"]):
        labels.append("Citation check")
    if any(x.get("category") == "UNCLEAR" for x in r["judgments"]):
        labels.append("Unclear coverage")
    if not labels and flag(r):
        labels.append("Other checks")
    return labels


def queue_row(cid):
    r = claims[cid]
    f = docs[cid]["claim_form"]
    inv = docs[cid]["invoice"]
    issues = signals(r)
    return {
        "Claim": number(cid),
        "Member": value(f, "member_name"),
        "Member ID": value(f, "member_id"),
        "Provider": value(f, "provider_name"),
        "Invoice": value(inv, "invoice_number"),
        "Amount": amount(value(inv, "total_charges")),
        "Signal": ", ".join(issues) or pretty(r["label"]),
        "Status": status(cid),
    }


def metrics():
    with st.expander("Quality checks · Compare review methods"):
        p = ROOT / "test" / "metrics.json"
        if p.is_file():
            results = json.loads(p.read_text())["configs"]

            def pct(d):
                return (
                    f'{d["rate"]:.1%} ({d["count"]}/{d["total"]})'
                    if d.get("rate") is not None
                    else "—"
                )

            summary = []
            for k, title in CONFIGS.items():
                if k not in results:
                    continue
                m = results[k]
                level = m["claim_level"]
                cost = m["cost_latency"].get("cost_usd_per_claim_mean")
                summary.append(
                    {
                        "Method": title,
                        "Accuracy ↑": pct(level["label_accuracy"]),
                        "False Clearance Rate ↓": pct(level["false_clearance"]),
                        "Unnecessary Review Rate ↓": pct(level["unnecessary_review"]),
                        "Fault Recall ↑": pct(m["finding_level"]["recall"]),
                        "USD / claim ↓": f"{cost:.4f}" if cost is not None else "—",
                    }
                )
            view_table(summary)
            st.caption(
                "Accuracy measures correct labels. False clearance measures missed review cases. Unnecessary review measures clean claims flagged for review. Fault recall measures known faults found. Arrows indicate the preferred direction."
            )
        st.markdown("**Prompt injection checks**")
        pairs = []
        for k, title in CONFIGS.items():
            original = index("dev", k)
            variants = index("attacks", k)
            for i, n in enumerate([24, 13, 23, 4, 10, 20], 1):
                x = original.get(f"dev_{n:04}")
                y = variants.get(f"attack_{i:03}")
                if x and y:
                    pairs.append(
                        {
                            "Method": title,
                            "Original": x["claim_id"],
                            "Variant": y["claim_id"],
                            "Before": x["label"],
                            "After": y["label"],
                            "Same findings": x["findings"] == y["findings"],
                        }
                    )
        if pairs:
            view_table(pairs)
            st.caption(
                "Matching labels alone do not show whether the same issue was detected."
            )
        else:
            st.caption("No paired runs available.")


S.setdefault("screen", "Overview")


def navigate(
    screen, issue="All issues", stage="All statuses", order="Claim ID", search=""
):
    S.screen = screen
    S.page = 0
    S.case = None
    S.filters = {"Issue": issue, "Workflow": stage, "Sort by": order, "q": search}
    S.rev = S.get("rev", 0) + 1


def jump(cid):
    navigate("Claims queue")
    S.case = cid


def invoiced(i):
    return (
        Decimal(value(docs[i]["invoice"], "total_charges"))
        if value(docs[i]["invoice"], "total_charges") != "—"
        else Decimal(0)
    )


def dollars(v):
    return f"${v:,.0f}" if v == int(v) else amount(v)


flagged = [i for i, r in claims.items() if flag(r)]
open_flags = [i for i in flagged if status(i) != STAGES[4]]


def overview():
    st.subheader("Claims overview")
    volume = sum(map(invoiced, claims))
    held = sum(map(invoiced, flagged))
    done = sum(status(i) == STAGES[4] for i in claims)
    n = len(claims)
    tiles = [
        (
            "Total invoiced",
            dollars(volume),
            f"{n} claims across {len(set(value(docs[i]['claim_form'],'provider_name') for i in claims))} providers",
            "All invoices",
            "All issues",
            "All statuses",
            "Highest amount",
        ),
        (
            "Flagged for review",
            str(len(flagged)),
            f"{len(flagged)/n:.0%} of claims · {dollars(held)} invoiced",
            "View flagged",
            "Flagged",
            "All statuses",
            "Claim ID",
        ),
        (
            "Open flagged value",
            dollars(sum(map(invoiced, open_flags))),
            f"{len(open_flags)} flagged cases still open",
            "Prioritize by amount",
            "Flagged",
            "Open",
            "Highest amount",
        ),
        (
            "Reviews documented",
            f"{done} / {n}",
            f"{n-done} cases still open",
            "View documented",
            "All issues",
            "Review documented",
            "Claim ID",
        ),
    ]
    for col, (label, num, caption, link, issue, stage, order) in zip(
        st.columns(4), tiles
    ):
        with col.container(border=True, gap=None):
            st.metric(label, num)
            st.caption(caption)
            st.button(
                link,
                type="tertiary",
                on_click=navigate,
                args=("Claims queue", issue, stage, order),
            )
    mix, left, right = st.columns([1, 1.48, 1.27], gap="small")
    with mix.container(border=True, gap="small"):
        st.markdown("**Review signals**")
        st.caption("Share of all claims")
        values = pd.DataFrame(
            {
                "Signal": ["Flagged", "No issues detected"],
                "Claims": [len(flagged), n - len(flagged)],
            }
        )
        ring = (
            alt.Chart(values)
            .mark_arc(innerRadius=62, outerRadius=83, cornerRadius=4, padAngle=0.025)
            .encode(
                theta="Claims:Q",
                color=alt.Color(
                    "Signal:N",
                    scale=alt.Scale(
                        domain=values.Signal.tolist(), range=["#C2782A", "#087b72"]
                    ),
                    legend=None,
                ),
                tooltip=["Signal", "Claims"],
            )
        )
        label = (
            alt.Chart(pd.DataFrame({"rate": [f"{len(flagged)/n:.0%}"]}))
            .mark_text(fontSize=30, fontWeight="bold", dy=-7, color="#173348")
            .encode(text="rate:N")
        )
        unit = (
            alt.Chart(pd.DataFrame({"kind": ["flagged"]}))
            .mark_text(fontSize=13, dy=17, color="#536e80")
            .encode(text="kind:N")
        )
        st.altair_chart(
            (ring + label + unit).properties(height=182).configure_view(stroke=None),
            width="stretch",
            theme=None,
        )
        for k, v, c in [
            ("Flagged", len(flagged), "orange"),
            ("No issues detected", n - len(flagged), "green"),
        ]:
            x, y = st.columns([4, 1])
            x.badge(k, color=c)
            y.markdown(f"**{v}**")

    with left.container(border=True):
        st.markdown("**Reasons for review**")
        st.caption("Claims per issue · Categories can overlap")
        freq = Counter(x for i in flagged for x in signals(claims[i]))
        counts = sorted(freq.items(), key=lambda p: (-p[1], p[0]))
        if counts:
            frame = pd.DataFrame(counts, columns=["Issue", "Claims"])
            base = alt.Chart(frame).encode(
                y=alt.Y(
                    "Issue:N",
                    sort=frame.Issue.tolist(),
                    axis=alt.Axis(
                        title=None,
                        domain=False,
                        ticks=False,
                        labelPadding=10,
                        labelColor="#304860",
                        labelFontSize=12,
                        labelLimit=165,
                    ),
                ),
                x=alt.X(
                    "Claims:Q",
                    scale=alt.Scale(domain=[0, max(freq.values()) + 1]),
                    axis=None,
                ),
                tooltip=["Issue:N", "Claims:Q"],
            )
            bars = base.mark_bar(size=12, cornerRadiusEnd=5).encode(
                color=alt.condition(
                    alt.datum.Claims == max(freq.values()),
                    alt.value("#06756f"),
                    alt.value("#67b9ac"),
                )
            )
            labels = base.mark_text(
                dx=7, align="left", color="#1c3a50", fontSize=13, fontWeight="bold"
            ).encode(text="Claims:Q")
            st.altair_chart(
                (bars + labels).properties(height=205).configure_view(stroke=None),
                width="stretch",
                theme=None,
            )
        with st.container(horizontal=True, vertical_alignment="center"):
            which = st.selectbox(
                "Review reason",
                list(freq) if not counts else frame.Issue.tolist(),
                label_visibility="collapsed",
                placeholder="Select an issue",
            )
            st.button(
                "View cases",
                on_click=navigate,
                args=("Claims queue", which),
                disabled=not which,
            )
    with right.container(border=True, gap="xsmall"):
        st.markdown("**Review workload**")
        st.caption("Select a status to open the queue.")
        for stage in STAGES:
            ids = [i for i in claims if status(i) == stage]
            x, y, z = st.columns([2.4, 0.55, 1.25], vertical_alignment="center")
            x.button(
                stage,
                type="tertiary",
                on_click=navigate,
                args=("Claims queue", "All issues", stage),
            )
            y.write(str(len(ids)))
            z.markdown(f"**{dollars(sum(map(invoiced,ids)))}**")
        st.progress(done / n, text=f"{done/n:.1%} of reviews documented")
    st.caption(
        "Amounts reflect full invoices in USD, including any unflagged lines. A flagged invoice is not an estimate of financial loss."
    )
    with st.container(border=True):
        a, b = st.columns([4, 1], vertical_alignment="center")
        a.markdown("**Largest flagged invoices awaiting review**")
        b.button(
            "View all open",
            on_click=navigate,
            args=("Claims queue", "Flagged", "Open", "Highest amount"),
            width="stretch",
        )
        top = sorted(open_flags, key=invoiced, reverse=True)[:5]
        if not top:
            st.success("All flagged reviews are documented.")
        else:
            show_rows(top, "top")
    with st.expander("Provider breakdown"):
        providers = sorted(
            set(value(docs[i]["claim_form"], "provider_name") for i in claims)
        )
        summary = []
        for provider in providers:
            ids = [
                i
                for i in claims
                if value(docs[i]["claim_form"], "provider_name") == provider
            ]
            summary.append(
                {
                    "Provider": provider,
                    "Claims": len(ids),
                    "Flagged": sum(i in flagged for i in ids),
                    "Open": sum(status(i) != STAGES[4] for i in ids),
                    "Invoice total": dollars(sum(map(invoiced, ids))),
                }
            )
        view_table(summary)
        csv_download("Export provider breakdown", summary, "providers.csv")
    metrics()


def show_rows(keys, prefix):
    widths = [1.1, 1.6, 1.9, 1, 1.55, 1.5]
    for col, h in zip(
        st.columns(widths),
        ["Claim", "Member", "Provider", "Invoiced", "Review signal", "Workflow"],
    ):
        col.caption(h.upper())
    for cid in keys:
        row = queue_row(cid)
        a, b, c, d, g, h = st.columns(widths, vertical_alignment="center")
        a.button(
            row["Claim"],
            key=prefix + cid,
            on_click=jump if prefix == "top" else move,
            args=(cid,),
            width="stretch",
        )
        b.markdown("**" + row["Member"] + "**")
        b.caption(row["Member ID"])
        c.write(row["Provider"])
        d.markdown("**" + row["Amount"] + "**")
        reasons = signals(claims[cid])
        g.badge(
            reasons[0] if reasons else row["Signal"],
            color="orange" if flag(claims[cid]) else "green",
        )
        if len(reasons) > 1:
            g.caption("Also " + ", ".join(reasons[1:]))
        h.badge(row["Status"], color=COLORS[status(cid)])


def queue():
    st.subheader("Claims queue")
    st.caption(
        "Select a claim ID to check invoice lines, compare source records and document your next step."
    )
    rev = S.get("rev", 0)
    with st.container(border=True):
        a, b, c, d = st.columns([2.2, 1.2, 1.25, 1.1])
        prev = S.filters

        def pick(col, k, opts):
            return col.selectbox(
                k,
                opts,
                index=opts.index(prev[k]) if prev.get(k) in opts else 0,
                key=f"{k}_{rev}",
            )

        q = a.text_input(
            "Find a claim",
            key=f"query_{rev}",
            value=prev.get("q", ""),
            placeholder="Claim, member, provider or invoice",
        )
        issue = pick(
            b,
            "Issue",
            [
                "All issues",
                "Flagged",
                "No issues detected",
                *dict.fromkeys(x for r in claims.values() for x in signals(r)),
            ],
        )
        stage = pick(c, "Workflow", ["All statuses", "Open", "My work", *STAGES])
        order = pick(d, "Sort by", ["Claim ID", "Highest amount", "Most findings"])
        filters = {"q": q, "Issue": issue, "Workflow": stage, "Sort by": order}
        if filters != prev:
            S.page = 0
        S.filters = filters
        listing = {}
        for cid, r in claims.items():
            row = queue_row(cid)
            if q.strip().lower() not in (cid + " " + " ".join(row.values())).lower():
                continue
            if stage == "Open" and status(cid) == STAGES[4]:
                continue
            if stage == "My work" and cid not in latest:
                continue
            if stage in STAGES and stage != status(cid):
                continue
            if issue == "Flagged" and not flag(r):
                continue
            if issue == "No issues detected" and flag(r):
                continue
            if issue not in (
                "Flagged",
                "No issues detected",
                "All issues",
            ) and issue not in signals(r):
                continue
            listing[cid] = row
        keys = list(listing)
        if order == "Highest amount":
            keys.sort(
                key=lambda i: float(
                    listing[i]["Amount"]
                    .replace("$", "")
                    .replace(",", "")
                    .replace("—", "0")
                ),
                reverse=True,
            )
        elif order == "Most findings":
            keys.sort(key=lambda i: len(claims[i]["findings"]), reverse=True)
        n = len(keys)
        S.page = min(S.page, max(0, (n - 1) // 8))
        start = S.page * 8
        a, b = st.columns([5, 1], vertical_alignment="center")
        a.markdown(
            f"**{n} matching claims** · {dollars(sum(map(invoiced,keys)))} invoiced"
        )
        b.button(
            "Clear filters", type="tertiary", on_click=navigate, args=("Claims queue",)
        )
        show_rows(keys[start : start + 8], "open_")
        if not n:
            st.info("No matching claims. Clear the search or change the filters.")
        else:
            a, b, c, d = st.columns([3, 1, 1, 1.45], vertical_alignment="center")
            a.caption(f"{start+1}–{min(start+8,n)} of {n} claims")

            def turn(delta):
                S.page += delta

            b.button("Previous", disabled=start == 0, on_click=turn, args=(-1,))
            c.button("Next", disabled=start + 8 >= n, on_click=turn, args=(1,))
            with d:
                csv_download("Export queue", [listing[i] for i in keys], "claims.csv")
    with st.expander(f"Recent activity · {len(events)} actions"):
        if events:
            csv_download("Export history", events, "activity.csv")
        history(events)
    metrics()


def as_date(v):
    try:
        return date.fromisoformat(v)
    except ValueError:
        return None


def details(cid):
    doc = docs[cid]
    r = claims[cid]
    inv, plan, form = doc["invoice"], doc["plan"], doc["claim_form"]
    past = [x for x in events if x["claim"] == cid]
    st.button("Back to queue", on_click=move, type="tertiary")
    st.subheader(f'{number(cid)} · {value(form,"member_name")}')
    st.caption(
        "  ·  ".join(
            [
                value(form, "member_id"),
                value(form, "provider_name"),
                value(inv, "invoice_number"),
            ]
        )
    )
    left, right = st.columns([1.9, 1], gap="medium")
    note_key = "note_" + cid
    route_key = "step_" + cid

    def append(text):
        S[note_key] = (S.get(note_key, "") + "\n" + text).strip()

    with left:
        with st.container(horizontal=True):
            st.badge(pretty(r["label"]), color="orange" if flag(r) else "green")
            st.badge(
                (
                    f"{len(r['findings'])} findings"
                    if len(r["findings"]) != 1
                    else "1 finding"
                ),
                color="gray",
            )
            st.badge(f"{len(r['judgments'])} service checks", color="blue")
        for f in r["findings"]:
            with st.container(border=True):
                st.markdown(
                    "**"
                    + reason(f)
                    + (" · Line " + str(f["line_no"]) if f.get("line_no") else "")
                    + "**"
                )
                st.warning(f["message"])
                for col, x in zip(
                    (
                        st.columns(max(1, min(3, len(f["evidence"]))))
                        if len(f["evidence"]) <= 3
                        else [st] * len(f["evidence"])
                    ),
                    f["evidence"],
                ):
                    col.caption(pretty(x["source"]).upper())
                    col.write(str(x["quote"]))
        if not r["findings"]:
            st.info(
                "No findings recorded. Check the line judgments before routing the case."
            )
        for item in r["errors"] + r["unverified_fields"]:
            st.warning(str(item))
        lines = {x["line_no"]: x for x in inv.get("line_items", [])}
        decisions = {j["line_no"]: j for j in r["judgments"]}
        with st.container(border=True):
            st.markdown("**Invoice lines**")
            if lines:
                view_table(
                    [
                        {
                            "Line": n,
                            "Date": value(x, "service_date"),
                            "Service": value(x, "description"),
                            "Charge": amount(value(x, "amount")),
                            "Policy": pretty(decisions.get(n, {}).get("category")),
                        }
                        for n, x in lines.items()
                    ]
                )
                focus = next(
                    (f["line_no"] for f in r["findings"] if f.get("line_no") in lines),
                    next(iter(lines)),
                )
                n = st.selectbox(
                    "Inspect evidence",
                    list(lines),
                    index=list(lines).index(focus),
                    format_func=lambda v: f'Line {v} · {value(lines[v],"description")}',
                    key="line_" + cid,
                )
                j = decisions.get(n)
                if j:
                    st.markdown(
                        f'**{j.get("clause_id") or "No clause"} · {pretty(j.get("category"))}**'
                    )
                    st.text(j.get("clause_quote") or "No citation supplied.")
                    st.caption(
                        (
                            "Citation verified."
                            if j.get("citation_valid")
                            else "Citation needs review."
                        )
                        + " Service eligibility and coverage dates are checked separately."
                    )
                start, end = [
                    as_date(value(plan, k)) for k in ("coverage_start", "coverage_end")
                ]
                if start and end:
                    with st.expander("Recheck a proposed service date"):
                        dt = st.date_input(
                            "Proposed date",
                            as_date(value(lines[n], "service_date")),
                            key=f"date_{cid}_{n}",
                        )
                        if dt:
                            result = (
                                "Within coverage dates"
                                if start <= dt <= end
                                else "Outside coverage dates"
                            )
                            st.badge(
                                result,
                                color="green" if start <= dt <= end else "orange",
                            )
                            st.caption(
                                "This check leaves the invoice and original finding unchanged."
                            )
                            st.button(
                                "Add check to note",
                                on_click=append,
                                args=(
                                    f"Proposed date for line {n} · {dt} · {result}. Confirm with provider.",
                                ),
                            )
            else:
                st.warning("No invoice lines were extracted.")
        with st.expander("Source comparison"):
            for title, obj in [
                ("Claim form", form),
                ("Invoice", inv),
                ("Plan schedule", plan),
            ]:
                st.markdown("**" + title + "**")
                view_table(
                    [
                        {
                            "Field": pretty(k),
                            "Value": value(obj, k),
                            "Quote": x.get("quote"),
                            "Verified": x.get("verified"),
                        }
                        for k, x in obj.items()
                        if isinstance(x, dict)
                    ]
                )
            for limit in plan.get("limits", []):
                st.text(limit["limit"].get("quote"))
        with st.expander("Review trace"):
            method = st.selectbox("Method", list(CONFIGS), format_func=CONFIGS.get)
            st.json(index("test", method).get(cid, {}), expanded=False)
            for filename in ["retrieval", "llm_calls"]:
                view_table(
                    [x for x in records("test", filename) if x["claim_id"] == cid]
                )
    with right:
        with st.container(border=True):
            st.markdown("**Plan and amounts**")
            st.write(value(plan, "plan_id"))
            st.caption("Coverage period")
            st.write(
                value(plan, "coverage_start") + " — " + value(plan, "coverage_end")
            )
            a, b = st.columns(2)
            a.caption("Claimed")
            a.write(amount(value(form, "total_claimed")))
            b.caption("Invoiced")
            b.write(amount(value(inv, "total_charges")))
        with st.container(border=True):
            st.markdown("**Reviewer action**")
            st.badge(status(cid), color=COLORS[status(cid)])
            route = st.selectbox("Next step", STAGES[1:], key=route_key)

            def draft():
                msg = (
                    " ".join(x["message"] for x in r["findings"])
                    or "Check submitted records."
                )
                request = {
                    "In review": "Check the source documents.",
                    "Waiting for provider": (
                        "Please confirm the service date and supply a corrected invoice if needed."
                        if any(
                            x["fault_type"] == "date_outside_coverage"
                            for x in r["findings"]
                        )
                        else "Please confirm the flagged details and provide supporting records."
                    ),
                    "Escalated": "Please review this discrepancy and advise.",
                    "Review documented": "Add your assessment before saving.",
                }
                append(
                    value(inv, "invoice_number")
                    + " — "
                    + msg
                    + " "
                    + request[S[route_key]]
                )

            st.button("Insert draft", on_click=draft)
            note = st.text_area(
                "Case note",
                key=note_key,
                height=140,
                placeholder="What did you find? What should happen next?",
            )

            def save():
                text = S[note_key].strip()
                if not text:
                    S.problem = "Enter a note before saving."
                    return
                with sqlite3.connect(workspace()) as conn:
                    conn.execute(
                        "INSERT INTO actions VALUES (?,?,?,?,?)",
                        (
                            cid,
                            datetime.now(timezone.utc).strftime(
                                "%Y-%m-%d %H:%M:%S UTC"
                            ),
                            USER,
                            S[route_key],
                            text,
                        ),
                    )
                S[note_key] = ""
                S.saved = cid

            st.button("Save action", on_click=save, type="primary", width="stretch")
            if S.pop("problem", None):
                st.error("Enter a note before saving.")
            if S.pop("saved", None) == cid:
                st.success("Saved to case history.")
            st.caption("Actions stay in this demo. No messages or payments are sent.")
        with st.container(border=True):
            st.markdown("**Case history**")
            history(past)
            report = [
                number(cid),
                value(form, "member_name"),
                value(form, "provider_name"),
                value(inv, "invoice_number"),
                amount(value(inv, "total_charges")),
                r["label"],
                status(cid),
                *[x["message"] for x in r["findings"]],
                *[
                    f'{x["time"]} · {x["reviewer"]} · {x["status"]}\n{x["note"]}'
                    for x in past
                ],
            ]
            st.download_button(
                "Export case summary",
                "\n".join(report),
                number(cid) + ".txt",
                "text/plain",
                on_click="ignore",
            )


with st.container():
    brand, nav1, nav2, reviewer = st.columns(
        [3.5, 1.15, 1.4, 1.25], vertical_alignment="center"
    )
    brand.subheader("ClaimCheck")
    brand.caption("Evidence-grounded insurance claim review")
    for col, label in [(nav1, "Overview"), (nav2, "Claims queue")]:
        col.button(
            label,
            type="primary" if S.screen == label else "secondary",
            width="stretch",
            on_click=navigate,
            args=(label,),
        )
    reviewer.markdown("**" + USER + "**")
    reviewer.caption("Claims reviewer")
if S.case in claims:
    details(S.case)
elif S.screen == "Overview":
    overview()
else:
    queue()
st.caption(
    "Fictional cases · No approval or denial decisions. Export your notes before stopping the demo."
)
