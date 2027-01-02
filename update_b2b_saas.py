#!/usr/bin/env python3
"""Rebuilds the public daily-updated list of US and US-remote B2B SaaS, AI, cloud,
cybersecurity, and fintech sales jobs (Enterprise AE, Mid-Market AE, Solutions Engineer,
SaaS SDR/BDR, Sales Leadership, Account Management/CS, Revenue Operations).

Primary source: https://salesjobs.now/feeds/b2b-saas-sales-jobs.json (CC BY 4.0)
Live bootstrap fallback (when the primary JSON feed is still in the deploy line):
reads live roles, posted pay bands, and 2027 quota benchmarks from https://salesjobs.now/api/mcp
(find_b2b_saas_sales_roles, get_sales_pay, get_sales_quota_benchmarks).

Standard library only. Writes nothing if too few rows are read so the last good list stays.
"""
import csv
import datetime as dt
import html
import io
import json
import os
import re
import sys
import urllib.error
import urllib.request

SITE = "https://salesjobs.now"
OWNER = "founden-bot"
REPO = "us-sales-jobs-ote-dataset-2027"
TAG = "utm_source=github&utm_medium=b2b-saas-sales-list&utm_campaign=q1-quota-reset-2027"
ROOT = os.environ.get("ROOT", os.path.dirname(os.path.abspath(__file__)))
SOURCE = os.environ.get("SOURCE") or f"{SITE}/feeds/b2b-saas-sales-jobs.json"
FEWEST = 25
README_SIZE = 88_000
COMPANY_MIN = 3
MD_DIR = "b2b-saas"
HTML_DIR = "docs/b2b-saas"

STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado", "CT": "Connecticut",
    "DE": "Delaware", "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois",
    "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska",
    "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York", "NC": "North Carolina",
    "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island",
    "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia",
    "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
}

TRACKS = [
    ("enterprise-ae", "Enterprise & Strategic Account Executive", "/ote/enterprise-account-executive"),
    ("mid-market-ae", "Mid-Market & Commercial Account Executive", "/ote/mid-market-account-executive"),
    ("solutions-engineer", "Solutions Engineer & Pre-Sales", "/ote/sales-engineer"),
    ("saas-sdr-bdr", "SaaS SDR & BDR (Quota-Carrying Outbound)", "/ote/sdr-bdr"),
    ("sales-leadership", "Sales Leadership (Manager, Director, VP, CRO)", "/roles/sales-leadership"),
    ("account-management-cs", "Account Management, Renewals & Customer Success", "/ote/customer-success-manager"),
    ("revenue-operations", "Revenue Operations & Sales Operations", "/roles/revenue-operations"),
]
TRACK_LABEL = {tid: label for tid, label, _ in TRACKS}
TRACK_HUB = {tid: hub for tid, _, hub in TRACKS}

PAY_FLOORS = [
    (150000, "150k-plus", "$150k+ Posted Pay / OTE", "/sales-jobs-paying-150k"),
    (200000, "200k-plus", "$200k+ Posted Pay / OTE", "/sales-jobs-paying-200k"),
    (250000, "250k-plus", "$250k+ Posted Pay / OTE", "/sales-jobs-paying-200k"),
    (300000, "300k-plus", "$300k+ Posted Pay / OTE", "/sales-jobs-paying-200k"),
]

STATE_NAME_RE = re.compile(
    r"\b(" + "|".join(sorted(STATES.values(), key=len, reverse=True)) + r")\b",
    re.I,
)
STATE_CODE_RE = re.compile(r"(?:,\s*|\()([A-Z]{2})(?:\b|\))")


def tagged(url):
    if not url.startswith("http"):
        url = SITE + url
    sep = "&" if "?" in url else "?"
    if "utm_source=" in url:
        return url
    return f"{url}{sep}{TAG}"


def slugify(text):
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-") or "item"


def esc_cell(text):
    return (text or "").replace("|", "\\|").replace("\n", " ").strip()


def states_from_place(place):
    if not place:
        return []
    found = []
    for m in STATE_CODE_RE.finditer(place):
        code = m.group(1)
        if code in STATES and code not in found:
            found.append(code)
    for m in STATE_NAME_RE.finditer(place):
        name = m.group(1).lower()
        for code, full in STATES.items():
            if full.lower() == name and code not in found:
                found.append(code)
    return found


def parse_annual(pay_text):
    if not pay_text:
        return None, None
    if re.search(r"(/hr|per\s+hour|hourly|\bhr\b)", pay_text, re.I):
        return None, None
    vals = []
    for m in re.finditer(r"\$\s*(\d{2,3}),(\d{3})", pay_text):
        n = int(m.group(1)) * 1000 + int(m.group(2))
        if 40000 <= n <= 1000000:
            vals.append(n)
    for m in re.finditer(r"\$\s*(\d{2,3})(?:\.(\d))?\s*k\b", pay_text, re.I):
        n = int((int(m.group(1)) + (int(m.group(2)) / 10.0 if m.group(2) else 0)) * 1000)
        if 40000 <= n <= 1000000:
            vals.append(n)
    if not vals:
        return None, None
    return min(vals), max(vals)


def fetch_json(url, payload=None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {
        "User-Agent": "salesjobsnow-b2b-saas-list/1.0",
        "Accept": "application/json",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=45) as r:
        return json.loads(r.read().decode("utf-8", errors="replace"))


def mcp_call(name, arguments):
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }
    resp = fetch_json(f"{SITE}/api/mcp", payload=body)
    return resp.get("result", {}).get("structuredContent") or {}


def fallback_from_mcp():
    """Bootstrap live US B2B SaaS roles directly from SalesJobs.Now's public read-only MCP endpoint."""
    today = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    mcp_tracks = [
        ("enterprise-ae", "enterprise-ae"),
        ("mid-market-ae", "mid-market-ae"),
        ("sales-engineering", "solutions-engineer"),
        ("sdr-bdr", "saas-sdr-bdr"),
        ("sales-leadership", "sales-leadership"),
        ("account-management", "account-management-cs"),
        ("customer-success", "account-management-cs"),
    ]
    seen_urls = set()
    jobs = []
    for mcp_role, track_id in mcp_tracks:
        try:
            res = mcp_call("find_b2b_saas_sales_roles", {"role": mcp_role, "country": "US", "limit": 25})
        except Exception as e:
            print(f"MCP track {mcp_role} failed: {e}", file=sys.stderr)
            continue
        rows = (res.get("paying_partner_roles") or []) + (res.get("employer_roles") or [])
        for r in rows:
            url = (r.get("url") or "").split("?")[0]
            if not url or url in seen_urls:
                continue
            if r.get("apply_path") == "remote_project":
                continue
            seen_urls.add(url)
            pay_text = r.get("pay")
            low, high = parse_annual(pay_text)
            place = r.get("location") or ("Remote (US)" if r.get("remote") else "United States")
            floors = [f for f, _, _, _ in PAY_FLOORS if high and high >= f]
            jobs.append({
                "id": slugify(f"{r.get('company','')}-{r.get('title','')}-{len(jobs)}"),
                "company": r.get("company") or "Employer",
                "company_slug": slugify(r.get("company") or "employer"),
                "title": r.get("title") or "",
                "track": track_id,
                "work_type": r.get("role_kind"),
                "markets": ["saas"],
                "place": place,
                "states": states_from_place(place),
                "remote": bool(r.get("remote")),
                "pay_text": pay_text,
                "annual_low_usd": low,
                "annual_high_usd": high,
                "is_ote": bool(pay_text and re.search(r"\bote\b", pay_text, re.I)),
                "pay_floors": floors,
                "direct_partner": r.get("apply_path") in ("direct_partner", "partner_board_copy"),
                "posted": (r.get("listed") or today)[:10],
                "url": url,
            })

    pay_benchmarks = []
    try:
        pay_doc = mcp_call("get_sales_pay", {})
        for p in pay_doc.get("pay_by_work_type") or []:
            if p.get("work_type") in ("retail-sales", "other"):
                continue
            pay_benchmarks.append({
                "work_type": p.get("work_type"),
                "label": p.get("label"),
                "median_usd": p.get("median"),
                "typical_low_usd": p.get("typical_low"),
                "typical_high_usd": p.get("typical_high"),
                "rate_samples": p.get("rate_samples"),
                "employers": p.get("platforms"),
            })
    except Exception:
        pass

    quota_benchmarks = None
    try:
        qd = mcp_call("get_sales_quota_benchmarks", {})
        totals = qd.get("totals") or {}
        quota_benchmarks = {
            "ae_median_quota_usd": (qd.get("ae_annual_quota_usd") or {}).get("median"),
            "quota_to_ote_median": (qd.get("quota_to_ote_multiple") or {}).get("median"),
            "employers_stating_split": totals.get("employers_stating_split", 0),
            "employers_stating_quota": totals.get("employers_stating_quota", 0),
            "employers_stating_ramp": totals.get("employers_stating_ramp", 0),
            "source_url": f"{SITE}/sales-quota-benchmarks",
        }
    except Exception:
        pass

    by_track = {}
    for j in jobs:
        by_track[j["track"]] = by_track.get(j["track"], 0) + 1
    employers = len({j["company_slug"] for j in jobs})

    return {
        "site": SITE,
        "page": f"{SITE}/tech-sales-jobs",
        "repo": f"https://github.com/{OWNER}/{REPO}",
        "license": "CC BY 4.0, credit SalesJobs.Now",
        "read": today,
        "total_open_us_b2b_saas": len(jobs),
        "employers": employers,
        "tracks": [
            {"id": tid, "label": label, "open": by_track.get(tid, 0), "hub_url": f"{SITE}{hub}"}
            for tid, label, hub in TRACKS
        ],
        "pay_benchmarks": pay_benchmarks,
        "quota_benchmarks": quota_benchmarks,
        "jobs": jobs,
    }


def load_source():
    try:
        doc = fetch_json(SOURCE)
        if isinstance(doc, dict) and len(doc.get("jobs") or []) >= FEWEST:
            return doc
        print(f"Primary feed returned {len((doc or {}).get('jobs') or [])} rows; falling back to MCP", file=sys.stderr)
    except Exception as e:
        print(f"Primary feed unavailable ({e}); falling back to MCP", file=sys.stderr)
    return fallback_from_mcp()


def format_pay(j):
    if j.get("pay_text"):
        return j["pay_text"]
    low, high = j.get("annual_low_usd"), j.get("annual_high_usd")
    if low and high and low != high:
        return f"${low:,}-${high:,}/yr" + (" OTE" if j.get("is_ote") else "")
    if high:
        return f"${high:,}/yr" + (" OTE" if j.get("is_ote") else "")
    return "Not stated"


def md_table(rows):
    lines = [
        "| Company | Role | Track | Location | Posted Pay | Listed | Apply |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for j in rows:
        link = tagged(j["url"])
        loc = esc_cell(j.get("place") or "United States")
        if j.get("remote") and "remote" not in loc.lower():
            loc = f"Remote ({loc})"
        lines.append(
            f"| {esc_cell(j['company'])} | {esc_cell(j['title'])} | {esc_cell(TRACK_LABEL.get(j['track'], j['track']))} "
            f"| {loc} | {esc_cell(format_pay(j))} | {esc_cell(j.get('posted') or '')} | [View & apply]({link}) |"
        )
    return lines


def render_html(title, description, md_lines, canonical):
    body_parts = []
    in_table = False
    in_list = False
    for line in md_lines:
        s = line.strip()
        if not s:
            if in_table:
                body_parts.append("</tbody></table>")
                in_table = False
            if in_list:
                body_parts.append("</ul>")
                in_list = False
            continue
        if s.startswith("| ---"):
            continue
        if s.startswith("| ") and s.endswith(" |"):
            cells = [c.strip() for c in s[2:-2].split(" | ")]
            if not in_table:
                ths = "".join(f"<th>{html.escape(c)}</th>" for c in cells)
                body_parts.append(f"<table><thead><tr>{ths}</tr></thead><tbody>")
                in_table = True
            else:
                tds = []
                for c in cells:
                    m = re.match(r"^\[([^\]]+)\]\((https?://[^)]+)\)$", c)
                    if m:
                        tds.append(f'<td><a href="{html.escape(m.group(2))}">{html.escape(m.group(1))}</a></td>')
                    else:
                        tds.append(f"<td>{html.escape(c)}</td>")
                body_parts.append("<tr>" + "".join(tds) + "</tr>")
            continue
        if in_table:
            body_parts.append("</tbody></table>")
            in_table = False
        if s.startswith("# "):
            body_parts.append(f"<h1>{html.escape(s[2:])}</h1>")
        elif s.startswith("## "):
            body_parts.append(f"<h2>{html.escape(s[3:])}</h2>")
        elif s.startswith("- "):
            if not in_list:
                body_parts.append("<ul>")
                in_list = True
            item = html.escape(s[2:])
            item = re.sub(
                r"\[([^\]]+)\]\(([^)]+)\)",
                lambda m: f'<a href="{m.group(2)}">{m.group(1)}</a>',
                item,
            )
            body_parts.append(f"<li>{item}</li>")
        else:
            if in_list:
                body_parts.append("</ul>")
                in_list = False
            p = html.escape(s)
            p = re.sub(
                r"\[([^\]]+)\]\(([^)]+)\)",
                lambda m: f'<a href="{m.group(2)}">{m.group(1)}</a>',
                p,
            )
            body_parts.append(f"<p>{p}</p>")
    if in_table:
        body_parts.append("</tbody></table>")
    if in_list:
        body_parts.append("</ul>")
    return (
        "<!doctype html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">\n"
        f"<title>{html.escape(title)}</title>\n"
        f"<meta name=\"description\" content=\"{html.escape(description)}\">\n"
        f"<link rel=\"canonical\" href=\"{html.escape(canonical)}\">\n"
        "<style>body{font-family:system-ui,-apple-system,sans-serif;max-width:1100px;margin:0 auto;padding:24px;color:#111827;line-height:1.5}table{border-collapse:collapse;width:100%;margin:16px 0;font-size:14px}th,td{border:1px solid #e5e7eb;padding:8px 10px;text-align:left}th{background:#f9fafb}a{color:#1d4ed8}</style>\n"
        "</head>\n<body>\n"
        + "\n".join(body_parts)
        + "\n</body>\n</html>\n"
    )


def main():
    doc = load_source()
    jobs = doc.get("jobs") or []
    if len(jobs) < FEWEST:
        print(f"Only {len(jobs)} roles read (minimum {FEWEST}); keeping previous files.", file=sys.stderr)
        sys.exit(1)

    read_day = doc.get("read") or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    total_open = doc.get("total_open_us_b2b_saas") or len(jobs)
    employers = doc.get("employers") or len({j["company_slug"] for j in jobs})
    pages_base = f"https://{OWNER}.github.io/{REPO}/b2b-saas/"
    written = {}
    slice_counts = {}

    def add_slice(sub_md, title, intro_lines, rows, hub_url):
        md = [
            f"# {title}",
            "",
            f"All {len(rows)} roles listed below were confirmed open on {read_day}. The Listed column is the date the employer posted or refreshed the role, never an application deadline.",
            "",
            *intro_lines,
            "",
            f"- [Filter and apply on SalesJobs.Now]({tagged(hub_url)})",
            f"- [Benchmark your 2027 US SaaS OTE & percentile]({tagged('/tools/sales-ote-calculator')})",
            f"- [2027 US sales quota, split & ramp benchmarks]({tagged('/sales-quota-benchmarks')})",
            f"- [Practice MEDDPICC, cold-call, and OTE negotiation drills (free)]({tagged('/sales-interview-practice')})",
            "",
            *md_table(rows),
            "",
            f"Back to [full US B2B SaaS Sales Jobs index](../../us-b2b-saas-sales-jobs-2027.md). Source: [SalesJobs.Now]({tagged('/tech-sales-jobs')}), CC BY 4.0.",
            "",
        ]
        written[f"{MD_DIR}/{sub_md}"] = "\n".join(md)
        sub_html = sub_md[:-3] + ".html"
        written[f"{HTML_DIR}/{sub_html}"] = render_html(
            title,
            f"{len(rows)} open US B2B SaaS sales roles verified live on {read_day}, sourced directly from employer ATS boards.",
            md,
            pages_base + sub_html,
        )
        slice_counts[sub_md] = len(rows)

    # 1. Track slices
    for tid, label, hub in TRACKS:
        rows = [j for j in jobs if j.get("track") == tid]
        if rows:
            add_slice(
                f"tracks/{tid}.md",
                f"2027 US {label} Jobs (Open Now)",
                [f"Live US and US-remote {label} seats at B2B SaaS, AI, cloud, cybersecurity, and fintech employers."],
                rows,
                hub,
            )

    # 2. Remote US slice
    remote_rows = [j for j in jobs if j.get("remote")]
    if remote_rows:
        add_slice(
            "tracks/remote-us.md",
            "2027 Remote US B2B SaaS Sales Jobs (AE, SE, SDR, Leadership)",
            ["Live remote-eligible US tech and SaaS sales seats across Enterprise AE, Mid-Market AE, Solutions Engineer, SDR/BDR, and Sales Leadership."],
            remote_rows,
            "/remote-sales-jobs",
        )

    # 3. Pay-floor slices ($150k+, $200k+, $250k+, $300k+)
    for floor, slug, label, hub in PAY_FLOORS:
        rows = [j for j in jobs if (j.get("annual_high_usd") or 0) >= floor or floor in (j.get("pay_floors") or [])]
        if rows:
            add_slice(
                f"pay/{slug}.md",
                f"US B2B SaaS Sales Jobs Paying {label} (2027)",
                [f"Live US B2B SaaS sales roles whose employer postings state annual pay or OTE of at least ${floor:,}."],
                rows,
                hub,
            )

    # 4. State slices
    by_state = {}
    for j in jobs:
        for st in j.get("states") or []:
            if st in STATES:
                by_state.setdefault(st, []).append(j)
    ranked_states = sorted(by_state.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    for st, rows in ranked_states:
        if len(rows) >= 3:
            add_slice(
                f"states/{st.lower()}.md",
                f"2027 B2B SaaS Sales Jobs in {STATES[st]} ({st})",
                [f"Live B2B SaaS Account Executive, Solutions Engineer, SDR, and Sales Leadership roles open in {STATES[st]}."],
                rows,
                f"/{slugify(STATES[st])}-sales-jobs",
            )

    # 5. Top employer slices
    by_company = {}
    for j in jobs:
        by_company.setdefault((j["company_slug"], j["company"]), []).append(j)
    ranked_companies = sorted(by_company.items(), key=lambda kv: (-len(kv[1]), kv[0][1]))
    for (cslug, cname), rows in ranked_companies:
        if len(rows) >= COMPANY_MIN:
            add_slice(
                f"companies/{cslug}.md",
                f"2027 US Sales Jobs at {cname}",
                [f"Open US B2B sales roles read directly from {cname}'s careers page."],
                rows,
                f"/platforms/{cslug}",
            )

    # 6. Build README.md (strictly under README_SIZE so AI assistants read the complete page without truncation)
    qb = doc.get("quota_benchmarks") or {}
    readme = [
        "# 2027 US B2B SaaS Sales Jobs (Enterprise AE, Mid-Market AE, SE, SDR & Leadership)",
        "",
        f"Live list of **{len(jobs):,} verified open US B2B SaaS, AI, cloud, cybersecurity, and fintech sales roles** across **{employers:,} hiring companies** (from {total_open:,} open US tech sales roles tracked daily on [SalesJobs.Now]({tagged('/tech-sales-jobs')})). Updated twice daily directly from employer careers systems. Last verified: **{read_day}**.",
        "",
        "Every role below was confirmed open on the verification date above. The Listed column shows when the employer posted or refreshed the role, never an application deadline.",
        "",
        "## January 2027 Quota-Reset Tools & Benchmarks",
        "",
        f"- [2027 B2B Sales OTE & Commission Percentile Calculator (free)]({tagged('/tools/sales-ote-calculator')})",
        f"- [2027 Sales Commission Accelerator & W-2 Payout Calculator]({tagged('/tools/commission-accelerator-calculator')})",
        f"- [Live 2027 US Sales Quota, Base/Variable Split & Ramp Benchmarks]({tagged('/sales-quota-benchmarks')})",
        f"- [Base Salary vs. OTE Comparison Across US Sales Roles]({tagged('/base-salary-vs-ote')})",
        f"- [Free MEDDPICC, Cold-Call & OTE Negotiation Interview Drills]({tagged('/sales-interview-practice')})",
        f"- [Open CC BY 4.0 JSON Feed]({SITE}/feeds/b2b-saas-sales-jobs.json) | [Public MCP Server (no API key)]({SITE}/api/mcp)",
        "",
    ]

    if qb.get("ae_median_quota_usd") or qb.get("quota_to_ote_median"):
        readme += [
            "## Live 2027 US Sales Quota & Pay Snapshot",
            "",
        ]
        if qb.get("ae_median_quota_usd"):
            readme.append(f"- **Account Executive median annual quota:** ${int(qb['ae_median_quota_usd']):,}")
        if qb.get("quota_to_ote_median"):
            readme.append(f"- **Median quota-to-OTE multiple:** {qb['quota_to_ote_median']}x OTE")
        if qb.get("employers_stating_split"):
            readme.append(f"- **Employers stating base/variable split in open ads:** {qb['employers_stating_split']:,}")
        readme.append("")

    readme += ["## Browse by Role Track", ""]
    for tid, label, _ in TRACKS:
        rel = f"tracks/{tid}.md"
        if rel in slice_counts:
            readme.append(f"- [{label}]({MD_DIR}/{rel}) ({slice_counts[rel]} open roles)")
    if "tracks/remote-us.md" in slice_counts:
        readme.append(f"- [Remote US B2B SaaS Sales Jobs]({MD_DIR}/tracks/remote-us.md) ({slice_counts['tracks/remote-us.md']} open roles)")
    readme.append("")

    pay_links = [f"[{label}]({MD_DIR}/pay/{slug}.md) ({slice_counts[f'pay/{slug}.md']})" for _, slug, label, _ in PAY_FLOORS if f"pay/{slug}.md" in slice_counts]
    if pay_links:
        readme += ["## Browse by Posted Annual Pay / OTE Floor", "", "- " + " | ".join(pay_links), ""]

    state_links = [f"[{STATES[st]}]({MD_DIR}/states/{st.lower()}.md) ({slice_counts[f'states/{st.lower()}.md']})" for st, _ in ranked_states if f"states/{st.lower()}.md" in slice_counts]
    if state_links:
        readme += ["## Browse by US State", "", "- " + " | ".join(state_links[:25]), ""]

    readme += ["## Latest Open US B2B SaaS Sales Roles", ""]
    table = md_table(jobs)
    footer = [
        "",
        "## Data & Licensing",
        "",
        f"Published under CC BY 4.0 by [SalesJobs.Now]({tagged('/tech-sales-jobs')}). Machine-readable downloads in this repository: `data/b2b_saas_jobs_2027.json` and `data/b2b_saas_jobs_2027.csv`.",
        "",
    ]
    used = sum(len(l) + 1 for l in readme) + sum(len(l) + 1 for l in footer)
    room = max(0, README_SIZE - used)
    fits = 0
    while fits < len(table) and (room := room - len(table[fits]) - 1) > 0:
        fits += 1
    readme += table[:fits] + footer

    written["us-b2b-saas-sales-jobs-2027.md"] = "\n".join(readme)
    written[f"{HTML_DIR}/index.html"] = render_html(
        "2027 US B2B SaaS Sales Jobs (Enterprise AE, Mid-Market AE, SE, SDR & Leadership)",
        f"{len(jobs)} live open US B2B SaaS sales roles with posted pay and 2027 quota benchmarks, updated twice daily from SalesJobs.Now.",
        readme,
        pages_base,
    )
    written["data/b2b_saas_jobs_2027.json"] = json.dumps(doc, indent=1, ensure_ascii=False) + "\n"

    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["company", "title", "track", "place", "remote", "pay_text", "annual_low_usd", "annual_high_usd", "posted", "url"])
    for j in jobs:
        w.writerow([
            j.get("company", ""),
            j.get("title", ""),
            j.get("track", ""),
            j.get("place", ""),
            "true" if j.get("remote") else "false",
            j.get("pay_text") or "",
            j.get("annual_low_usd") or "",
            j.get("annual_high_usd") or "",
            j.get("posted") or "",
            tagged(j.get("url") or ""),
        ])
    written["data/b2b_saas_jobs_2027.csv"] = buf.getvalue()

    pages_list = [pages_base] + [
        pages_base + p[:-3] + ".html"
        for p in sorted(slice_counts, key=lambda p: (-slice_counts[p], p))
    ]
    written["data/b2b_saas_pages.txt"] = "\n".join(pages_list) + "\n"

    for rel, body in written.items():
        full = os.path.join(ROOT, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as f:
            f.write(body)

    print(
        f"Built {len(jobs)} US B2B SaaS sales roles across {employers} employers "
        f"({len(slice_counts)} slices, main md {len(written['us-b2b-saas-sales-jobs-2027.md']) // 1024} KB)"
    )


if __name__ == "__main__":
    main()
