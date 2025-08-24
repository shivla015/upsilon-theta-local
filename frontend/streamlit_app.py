# frontend/streamlit_app.py
import os
import re
import json
import shutil
import requests
import pandas as pd
import streamlit as st
from datetime import datetime, timedelta, timezone
from dateutil import parser as dtparser

# ==================== CONSTANTS ====================
PR_STORAGE_DIR = os.environ.get("PR_STORAGE_DIR", "storage/pr_albums")
PROTECTED_TABS = {"finances", "grades", "points"}  # normalized names
CAL_TTL_SEC = 300

FINANCE_STORAGE_DIR = os.environ.get("FINANCE_STORAGE_DIR", "storage/finance_metrics")
BANK_HISTORY_FILE = os.path.join(FINANCE_STORAGE_DIR, "bank_history.json")


# ==================== UTILS ====================
def norm(s: str) -> str:
    return " ".join(str(s).strip().lower().split())

def first_numeric(v):
    """Parse a value to float ($, commas, parentheses-negatives, blanks)."""
    if v is None:
        return None
    s = str(v).strip()
    if s == "" or s.lower() in {"nan", "none", "-"}:
        return None
    neg = s.startswith("(") and s.endswith(")")
    if neg:
        s = s[1:-1]
    s = s.replace("$", "").replace(",", "").replace("€", "").replace("£", "").strip()
    x = pd.to_numeric(s, errors="coerce")
    if pd.isna(x):
        return None
    x = float(x)
    return -x if neg else x

def fmt_money(x):
    return f"${x:,.2f}" if x is not None else "—"

def height_for_full_dataframe(df: pd.DataFrame, min_row_height: int = 34, header_h: int = 46, pad: int = 24) -> int:
    rows = max(len(df), 1)
    return header_h + rows * min_row_height + pad

def fetch_json(url: str, headers: dict | None = None, timeout: float = 15.0):
    r = requests.get(url, headers=headers or {}, timeout=timeout)
    r.raise_for_status()
    return r.json()

def get_sheet_df(api_url: str, sheet_name: str, headers: dict | None):
    data = fetch_json(f"{api_url}/sheet/{sheet_name}", headers=headers)
    return pd.DataFrame(data)

def slugify(s: str) -> str:
    s = re.sub(r"\s+", "-", s.strip().lower())
    s = re.sub(r"[^a-z0-9\-._]", "", s)
    return s or "album"

def ensure_dir(p: str):
    os.makedirs(p, exist_ok=True)

def find_sheet_name(sheets_list, *aliases):
    mm = {norm(x): x for x in sheets_list}
    for a in aliases:
        n = norm(a)
        if n in mm:
            return mm[n]
    return None

# ==================== CACHE HELPERS + OTHER HELPERS ====================
@st.cache_data(show_spinner=False, ttl=CAL_TTL_SEC)
def cached_get_sheets(api_url: str, headers: dict, cache_bust: int):
    return fetch_json(f"{api_url}/sheets?v={cache_bust}", headers=headers)

@st.cache_data(show_spinner=False, ttl=CAL_TTL_SEC)
def cached_get_sheet_df(api_url: str, sheet_name: str, headers: dict, cache_bust: int):
    data = fetch_json(f"{api_url}/sheet/{sheet_name}?v={cache_bust}", headers=headers)
    return pd.DataFrame(data)

@st.cache_data(show_spinner=False, ttl=CAL_TTL_SEC)
def cached_fetch_ics(ics_url: str, cache_bust: int) -> str:
    sep = "&" if "?" in ics_url else "?"
    r = requests.get(f"{ics_url}{sep}v={cache_bust}", timeout=15)
    r.raise_for_status()
    return r.text
def _ensure_dir(p: str):
    os.makedirs(p, exist_ok=True)

def _load_bank_history() -> dict:
    """Return {date_str: bank_amount_float}."""
    _ensure_dir(FINANCE_STORAGE_DIR)
    if not os.path.exists(BANK_HISTORY_FILE):
        return {}
    try:
        with open(BANK_HISTORY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}

def _save_bank_history(hist: dict):
    _ensure_dir(FINANCE_STORAGE_DIR)
    tmp = BANK_HISTORY_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(hist, f, indent=2)
    shutil.move(tmp, BANK_HISTORY_FILE)

def record_bank_snapshot(bank_value: float | None):
    """Store/overwrite today's end-of-day bank amount. Call once per render."""
    if bank_value is None:
        return
    hist = _load_bank_history()
    today = datetime.now().date().isoformat()
    hist[today] = float(bank_value)
    _save_bank_history(hist)

def build_cashflow_df(limit_days: int = 60) -> pd.DataFrame:
    """
    Returns a DataFrame indexed by date with a single column 'Cash Flow'
    = day-over-day change in bank amount. Only the last `limit_days` are kept.
    """
    hist = _load_bank_history()
    if not hist:
        return pd.DataFrame(columns=["Cash Flow"])
    dfh = pd.DataFrame(sorted(hist.items()), columns=["Date", "Bank"])
    dfh["Date"] = pd.to_datetime(dfh["Date"])
    dfh = dfh.set_index("Date").sort_index()
    dfh["Cash Flow"] = dfh["Bank"].diff()  # Δ vs prior day
    # keep only last `limit_days` and drop first NaN delta
    cutoff = pd.Timestamp(datetime.now().date() - timedelta(days=limit_days))
    dfh = dfh[dfh.index >= cutoff]
    df_plot = dfh.dropna(subset=["Cash Flow"])[["Cash Flow"]]
    return df_plot

# ==================== PROTECTED TABS ====================
def is_protected(tab_id: str) -> bool:
    return norm(tab_id) in PROTECTED_TABS

def display_label_for(tab_id: str) -> str:
    return f"{tab_id} 🔒" if is_protected(tab_id) else tab_id

def get_expected_password() -> str:
    pwd = os.environ.get("PROTECTED_TABS_PASSWORD", "")
    try:
        if not pwd and "PROTECTED_TABS_PASSWORD" in st.secrets:
            pwd = st.secrets["PROTECTED_TABS_PASSWORD"]
    except Exception:
        pass
    if not pwd:
        pwd = st.session_state.get("protected_tabs_password", "")
    return pwd

def require_unlock(tab_id: str) -> bool:
    """Render a password gate for protected tabs. Return True if unlocked/allowed."""
    if not is_protected(tab_id):
        return True

    key_base = norm(tab_id).replace(" ", "_")
    unlocked_key = f"unlocked_{key_base}"

    if st.session_state.get(unlocked_key):
        cols = st.columns([1, 6])
        with cols[0]:
            st.caption("🔓 Unlocked")
        with cols[1]:
            if st.button("Lock this tab", key=f"lock_{key_base}"):
                st.session_state[unlocked_key] = False
                st.rerun()
        st.write("")  # spacer
        return True

    st.info(f"🔒 **{tab_id}** is protected. Enter password to continue.")
    expected = get_expected_password()

    with st.form(f"unlock_form_{key_base}"):
        pw = st.text_input("Password", type="password", key=f"pwd_{key_base}")
        ok = st.form_submit_button("Unlock")
        if ok:
            if expected and pw == expected:
                st.session_state[unlocked_key] = True
                st.success("Unlocked")
                st.rerun()
            else:
                st.error("Incorrect password.")
    return False

# ==================== PAGE CONFIG & GLOBAL CSS ====================
st.set_page_config(
    page_title="Upsilon Theta Local Module",
    layout="wide",
    initial_sidebar_state="expanded",
)
st.markdown(
    """
    <style>
    [data-testid="stDataFrame"] thead tr th div p {
        text-align: center !important;
        font-weight: 700 !important;
    }
    </style>
    """,
    unsafe_allow_html=True,
)

# ==================== SIDEBAR ====================
with st.sidebar:
    st.markdown("## Settings")

    default_api = os.environ.get("API_URL", "http://127.0.0.1:8000")
    if "api_url" not in st.session_state:
        st.session_state.api_url = default_api
    if "api_key" not in st.session_state:
        st.session_state.api_key = ""
    if "refresh_token" not in st.session_state:
        st.session_state.refresh_token = 0
    if "calendar_ics_url" not in st.session_state:
        st.session_state.calendar_ics_url = os.environ.get("CALENDAR_ICS_URL", "")
    if "protected_tabs_password" not in st.session_state:
        st.session_state.protected_tabs_password = os.environ.get("PROTECTED_TABS_PASSWORD", "")

    st.session_state.api_url = st.text_input("API URL", st.session_state.api_url, key="api_url_input")
    st.session_state.api_key = st.text_input("API Key (optional)", st.session_state.api_key, type="password", key="api_key_input")

    st.session_state.calendar_ics_url = st.text_input(
        "Calendar ICS feed URL (Google Calendar public link)",
        st.session_state.calendar_ics_url,
        key="ics_url_input",
        help="Google Calendar → Settings → Integrate calendar → Public address in iCal format.",
    )

    st.session_state.protected_tabs_password = st.text_input(
        "Protected tabs password (admin)",
        st.session_state.protected_tabs_password,
        type="password",
        key="protected_pwd_admin",
        help="Used to unlock Finances, Grades, and Points tabs.",
    )

    if st.button("🔄 Refresh data", key="refresh_btn"):
        st.session_state.refresh_token += 1
        cached_get_sheets.clear(); cached_get_sheet_df.clear(); cached_fetch_ics.clear()
        st.rerun()

api_url = st.session_state.api_url.rstrip("/")
api_headers = {"x-api-key": st.session_state.api_key} if st.session_state.api_key else {}

# ==================== LOAD SHEET NAMES ====================
sheets = []
error_loading = None
try:
    sheets = cached_get_sheets(api_url, api_headers, st.session_state.refresh_token)
    if not isinstance(sheets, list):
        sheets = []
except Exception as e:
    error_loading = str(e)

st.markdown("# Upsilon Theta Local Module 🔻")

if error_loading:
    st.error(f"Failed to load sheet list from {api_url}/sheets\n\n{error_loading}")
    # don't stop completely; custom tabs can still work

hidden_names = {"grade_lookup"}
visible_sheets = [s for s in sheets if norm(s) not in hidden_names]

# ==================== HOME ====================
def render_home(api_url: str, headers: dict, sheets_list: list[str], cache_bust: int):
    st.markdown("## Home")

    # ---------- helper ----------
    def nonempty_count(df: pd.DataFrame, cols: list[str] | None = None) -> int:
        if df.empty:
            return 0
        if cols:
            mask = None
            for c in cols:
                if c in df.columns:
                    colmask = df[c].astype(str).str.strip().ne("")
                    mask = colmask if mask is None else (mask | colmask)
            if mask is not None:
                return int(mask.sum())
        # fallback: rows that aren’t entirely empty
        return int(len(df.dropna(how="all")))

    # ---------- Current Actives (Brother Info) ----------
    brother_sheet = find_sheet_name(sheets_list, "Brother Info", "brother_info", "brother-information")
    actives = None
    if brother_sheet:
        try:
            df_b = cached_get_sheet_df(api_url, brother_sheet, headers, cache_bust)
            # try to count on name-ish column; else non-empty rows
            cols_b = {norm(c): c for c in df_b.columns}
            name_col = next((cols_b[c] for c in ("brother name", "name", "brother", "full name") if c in cols_b), None)
            actives = nonempty_count(df_b, [name_col] if name_col else None)
        except Exception as e:
            st.warning(f"Couldn’t read Brother Info sheet: {e}")

    # ---------- PNM Count (Rush) ----------
    rush_sheet = find_sheet_name(sheets_list, "Rush")
    pnms = None
    if rush_sheet:
        try:
            df_r = cached_get_sheet_df(api_url, rush_sheet, headers, cache_bust)
            cols_r = {norm(c): c for c in df_r.columns}
            first_col = next((cols_r[c] for c in ("pnm first", "first name", "first") if c in cols_r), None)
            last_col  = next((cols_r[c] for c in ("pnm last", "last name", "last") if c in cols_r), None)
            # count rows where either first or last is filled
            cols_to_check = [c for c in [first_col, last_col] if c]
            pnms = nonempty_count(df_r, cols_to_check if cols_to_check else None)
        except Exception as e:
            st.warning(f"Couldn’t read Rush sheet: {e}")

    # ---------- UI ----------
    st.markdown(
        """
        <style>
          .home-wrap { width: 100%; display: flex; flex-direction: column; align-items: center; margin: 0 auto; }
          .home-blurb { font-size: 1.05rem; opacity: .9; max-width: 900px; text-align: center; line-height: 1.5;
                        margin: .25rem auto 1.5rem auto; }
          .home-kpi-label { font-size: .95rem; opacity: .75; text-align: center; margin: .25rem 0 .1rem 0; }
          .home-kpi-value { font-size: 2.2rem; font-weight: 800; text-align: center; margin: 0 0 1.25rem 0; }
          .home-desc { max-width: 900px; margin: 0 auto; }
          .home-desc h4 { margin: 1.25rem 0 .5rem 0; }
          .home-desc .item { margin: .25rem 0; }
          .home-desc .item b { white-space: nowrap; }
        </style>
        """,
        unsafe_allow_html=True,
    )

    # Blurb at the top
    st.markdown(
        '<div class="home-wrap"><div class="home-blurb">'
        'Welcome! This is the Local Module for Upsilon Theta. '
        'Use the tabs to review finances, manage events, and track chapter information; all in one place! '
        'YITB #208 :D'
        '</div></div>',
        unsafe_allow_html=True,
    )

    # Two KPIs side-by-side: Actives and PNMs
    k1, k2 = st.columns(2)
    with k1:
        st.markdown('<div class="home-kpi-label">Current Actives</div>', unsafe_allow_html=True)
        st.markdown(f'<div class="home-kpi-value">{actives if actives is not None else "—"}</div>', unsafe_allow_html=True)
    with k2:
        st.markdown('<div class="home-kpi-label">Current PNMs</div>', unsafe_allow_html=True)
        st.markdown(f'<div class="home-kpi-value">{pnms if pnms is not None else "—"}</div>', unsafe_allow_html=True)

    st.divider()

    # Tab descriptions
    st.markdown(
        """
        <div class="home-desc">
          <h4>What's inside</h4>
          <div class="item"><b>Calendar:</b> See all upcoming events. Updated automatically to keep plans as current as possible.</div>
          <div class="item"><b>Brother Info:</b> Information on all the current actives in the chapter.</div>
          <div class="item"><b>Rush:</b> Details on current PNMs and which brother is in contact with them, as well as their interest level.</div>
          <div class="item"><b>PR:</b> Upload photos and videos from past events for everyone to access, one easy and accessible way for everyone.</div>
          <div class="item"><b>GPA:</b> Shows chapter average cumalative and semeter GPA for you to compare yourself too.</div>
          <div class="item"><b>House:</b> Checklist for tasks that need to be done around the house.</div>
        </div>
        """,
        unsafe_allow_html=True,
    )

# ==================== FINANCES ====================
def finances_dashboard(df: pd.DataFrame, key_prefix: str):
    st.markdown("## Finances")
    if df.empty:
        st.info("No finance rows found.")
        return

    col_map = {norm(c): c for c in df.columns}
    def col_get(*name_variants):
        for name in name_variants:
            key = norm(name)
            if key in col_map:
                return col_map[key]
        return None

    c_bank_current = col_get("bank account amount", "bank account current amount", "bank account current")
    c_venmo_total  = col_get("venmo", "total venmo amount", "venmo amount")
    c_owed_dues    = col_get("owed dues", "total owed dues")
    c_rev_3m       = col_get("projected revenue", "projected revenue")
    c_exp_3m       = col_get("projected expenses", "projected expenses")

    row0 = df.iloc[0] if len(df) else pd.Series(dtype=object)

    k_bank_current = first_numeric(row0.get(c_bank_current))  if c_bank_current else None
    k_venmo_total  = first_numeric(row0.get(c_venmo_total))   if c_venmo_total  else None
    k_owed_dues    = first_numeric(row0.get(c_owed_dues))     if c_owed_dues    else None
    k_rev_3m       = first_numeric(row0.get(c_rev_3m))        if c_rev_3m       else None
    k_exp_3m       = first_numeric(row0.get(c_exp_3m))        if c_exp_3m       else None

    # Persist today's bank snapshot for cashflow chart
    record_bank_snapshot(k_bank_current)

    projected_bank_in_3m = None
    inputs = [k_bank_current, k_venmo_total, k_owed_dues, k_rev_3m, k_exp_3m]
    if any(v is not None for v in inputs):
        projected_bank_in_3m = (
            (k_bank_current or 0.0)
            + (k_venmo_total  or 0.0)
            + (k_owed_dues    or 0.0)
            + (k_rev_3m       or 0.0)
            - (k_exp_3m       or 0.0)
        )

    st.markdown(
        """
        <style>
        .center-block { text-align:center; }
        .hero { font-size: 2.0rem; font-weight: 700; margin: .25rem 0 .5rem 0; }
        .kpi-label { font-size: .95rem; opacity: .75; margin-top: .15rem; }
        .kpi-big { font-size: 2.2rem; font-weight: 800; margin: .25rem 0 1.25rem 0; }
        </style>
        """,
        unsafe_allow_html=True,
    )
    st.markdown('<div class="center-block kpi-label">Projected Bank Account Amount</div>', unsafe_allow_html=True)
    st.markdown(f'<div class="center-block kpi-big">{fmt_money(projected_bank_in_3m)}</div>', unsafe_allow_html=True)

    st.markdown('<div class="center-block kpi-label">Bank Account Current Amount</div>', unsafe_allow_html=True)
    st.markdown(f'<div class="center-block hero">{fmt_money(k_bank_current)}</div>', unsafe_allow_html=True)

    st.markdown('<div class="center-block kpi-label">Total Owed Dues</div>', unsafe_allow_html=True)
    st.markdown(f'<div class="center-block hero">{fmt_money(k_owed_dues)}</div>', unsafe_allow_html=True)

    left_kpi, right_kpi = st.columns(2)
    with left_kpi:
        st.markdown('<div class="center-block kpi-label">Projected Revenue</div>', unsafe_allow_html=True)
        st.markdown(f'<div class="center-block hero">{fmt_money(k_rev_3m)}</div>', unsafe_allow_html=True)
    with right_kpi:
        st.markdown('<div class="center-block kpi-label">Projected Expenses</div>', unsafe_allow_html=True)
        st.markdown(f'<div class="center-block hero">{fmt_money(k_exp_3m)}</div>', unsafe_allow_html=True)

    st.divider()

    def next_col_right(col_name: str) -> str | None:
        if col_name is None:
            return None
        try:
            idx = df.columns.get_loc(col_name)
        except Exception:
            return None
        if idx + 1 < len(df.columns):
            return df.columns[idx + 1]
        return None

    rev_name_col = find_sheet_name(df.columns, "revenue name", "upcoming revenue name", "revenue")
    exp_name_col = find_sheet_name(df.columns, "expense name", "upcoming expense name", "expense")
    rev_amt_col = next_col_right(rev_name_col)
    exp_amt_col = next_col_right(exp_name_col)

    left_tbl, right_tbl = st.columns(2)

    with left_tbl:
        st.subheader("Upcoming Revenue")
        if rev_name_col and rev_amt_col:
            rev = df[[rev_name_col, rev_amt_col]].copy()
            rev.rename(columns={rev_name_col: "Name", rev_amt_col: "Amount"}, inplace=True)
            rev = rev[rev["Name"].notna() & (rev["Name"].astype(str).str.strip() != "")]
            rev["Amount"] = rev["Amount"].map(first_numeric)
            rev = rev.dropna(how="all", subset=["Name", "Amount"])
            st.dataframe(rev, use_container_width=True, hide_index=True, height=height_for_full_dataframe(rev))
        else:
            st.info("Couldn’t locate the Upcoming Revenue table (need 'Revenue Name' and its Amount column).")

    with right_tbl:
        st.subheader("Upcoming Expenses")
        if exp_name_col and exp_amt_col:
            exp = df[[exp_name_col, exp_amt_col]].copy()
            exp.rename(columns={exp_name_col: "Name", exp_amt_col: "Amount"}, inplace=True)
            exp = exp[exp["Name"].notna() & (exp["Name"].astype(str).str.strip() != "")]
            exp["Amount"] = exp["Amount"].map(first_numeric)
            exp = exp.dropna(how="all", subset=["Name", "Amount"])
            st.dataframe(exp, use_container_width=True, hide_index=True, height=height_for_full_dataframe(exp))
        else:
            st.info("Couldn’t locate the Upcoming Expenses table (need 'Expense Name' and its Amount column).")

    st.divider()

    # --------- CONTRACT COUNTER (full-width) ---------
    st.markdown("## Contract Counter")

    # Find columns (robust to case/spacing)
    c_brother = find_sheet_name(df.columns, "brother name", "brother", "name")
    c_owed    = find_sheet_name(df.columns, "owed")
    c_paid    = find_sheet_name(df.columns, "paid")
    c_plan    = find_sheet_name(df.columns, "payment plan", "payment_plan", "plan")

    required = [c_brother, c_owed, c_paid]
    if all(required):
        # Assemble columns (Brother, Owed, Paid, Payment Plan*)
        cols = [c_brother, c_owed, c_paid] + ([c_plan] if c_plan else [])
        cc = df[cols].copy()

        rename_map = {c_brother: "Brother", c_owed: "Owed", c_paid: "Paid"}
        if c_plan:
            rename_map[c_plan] = "Payment Plan"
        cc.rename(columns=rename_map, inplace=True)

        # keep only rows with a brother name
        cc = cc[cc["Brother"].notna() & (cc["Brother"].astype(str).str.strip() != "")]

        # numeric cleanup + pretty money for Owed/Paid
        cc["Owed"] = cc["Owed"].map(first_numeric)
        cc["Paid"] = cc["Paid"].map(first_numeric)

        cc_display = cc.copy()
        cc_display["Owed"] = cc_display["Owed"].map(fmt_money)
        cc_display["Paid"] = cc_display["Paid"].map(fmt_money)

        # show table (full width, no index; headers already centered/bold via global CSS)
        st.dataframe(
            cc_display,
            use_container_width=True,
            hide_index=True,
            height=height_for_full_dataframe(cc_display),
        )
    else:
        st.info("Couldn’t locate the Contract Counter (need 'Brother Name', 'Owed', and 'Paid' columns).")

        st.divider()
    st.markdown("## Daily Cash Flow (Bank Balance)")

    cf = build_cashflow_df(limit_days=90)  # show last ~3 months
    if cf.empty:
        st.caption("Cash flow will appear after at least two daily snapshots are recorded.")
    else:
        # Show line graph of daily cash in/out; positive = net inflow, negative = outflow
        st.line_chart(cf, use_container_width=True)
        with st.expander("Details"):
            st.dataframe(
                cf.rename(columns={"Cash Flow": "Δ (in/out)"}),
                use_container_width=True,
                hide_index=False,
                height=height_for_full_dataframe(cf),
            )



# ==================== GENERIC SHEET TABLE ====================
def simple_table(title: str, df: pd.DataFrame):
    st.markdown(f"## {title}")
    if df.empty:
        st.caption("No rows.")
        return
    if df.columns.duplicated().any():
        df = df.loc[:, ~df.columns.duplicated()]
    st.dataframe(df, use_container_width=True, hide_index=True, height=height_for_full_dataframe(df))

# ==================== PR TAB ====================
def load_album_index() -> dict:
    ensure_dir(PR_STORAGE_DIR)
    idx_path = os.path.join(PR_STORAGE_DIR, "_index.json")
    if not os.path.exists(idx_path):
        return {"albums": []}
    try:
        with open(idx_path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"albums": []}

def save_album_index(idx: dict):
    ensure_dir(PR_STORAGE_DIR)
    idx_path = os.path.join(PR_STORAGE_DIR, "_index.json")
    tmp = idx_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(idx, f, indent=2)
    shutil.move(tmp, idx_path)

def render_pr_tab():
    st.markdown("## PR")
    st.caption("Create albums for events, upload photos/videos, and publish to the public gallery.")

    idx = load_album_index()

    st.subheader("Create New Album")
    c1, c2 = st.columns([2, 1])
    with c1:
        album_title = st.text_input("Album Title", key="pr_new_title")
        album_desc = st.text_area("Description (optional)", key="pr_new_desc")
    with c2:
        album_date = st.date_input("Event Date", value=datetime.now().date(), key="pr_new_date")
        publish_now = st.checkbox("Publish immediately", value=False, key="pr_new_publish")

    if st.button("Create Album", key="pr_create_btn"):
        if not album_title.strip():
            st.warning("Please enter an album title.")
        else:
            slug = slugify(album_title)
            folder = os.path.join(PR_STORAGE_DIR, slug); ensure_dir(folder)
            all_slugs = {a.get("slug") for a in idx["albums"]}
            base = slug; i = 2
            while slug in all_slugs:
                slug = f"{base}-{i}"; folder = os.path.join(PR_STORAGE_DIR, slug); i += 1
            ensure_dir(folder)
            album = {
                "title": album_title.strip(),
                "slug": slug,
                "description": album_desc.strip(),
                "event_date": str(album_date),
                "published": bool(publish_now),
                "items": [],
            }
            idx["albums"].append(album); save_album_index(idx)
            st.success(f"Album “{album['title']}” created.")
            st.rerun()

    st.divider()

    st.subheader("Upload Media to Album")
    album_titles = [f"{a['title']} ({a['slug']})" for a in idx["albums"]]
    album_by_slug = {a["slug"]: a for a in idx["albums"]}
    selected_album = None
    if album_titles:
        choice = st.selectbox("Choose album", album_titles, key="pr_choose_album")
        m = re.search(r"\((.+)\)$", choice)
        selected_album = album_by_slug[m.group(1)] if m else None

    uploads = st.file_uploader(
        "Select photos/videos",
        type=["png","jpg","jpeg","gif","webp","heic","mp4","mov","m4v","webm","mkv"],
        accept_multiple_files=True,
        key="pr_uploader",
    )

    if st.button("Upload Files", key="pr_upload_btn"):
        if not selected_album:
            st.warning("Please select an album.")
        elif not uploads:
            st.warning("Please choose at least one file.")
        else:
            folder = os.path.join(PR_STORAGE_DIR, selected_album["slug"]); ensure_dir(folder)
            added = 0
            for f in uploads:
                fname = re.sub(r"[^\w.\-]", "_", f.name)
                dest = os.path.join(folder, fname)
                with open(dest, "wb") as out:
                    out.write(f.getbuffer())
                media_type = "video" if fname.lower().endswith((".mp4",".mov",".m4v",".webm",".mkv")) else "image"
                selected_album["items"].append({"filename": fname, "type": media_type, "uploaded_at": datetime.now(timezone.utc).isoformat()})
                added += 1
            save_album_index(idx)
            st.success(f"Uploaded {added} file(s) to “{selected_album['title']}”.")
            st.rerun()

    if selected_album:
        pub_col1, pub_col2 = st.columns([1,3])
        with pub_col1:
            if st.button(("Unpublish" if selected_album["published"] else "Publish") + " Album", key="pr_toggle_pub"):
                selected_album["published"] = not selected_album["published"]
                save_album_index(idx); st.rerun()
        with pub_col2:
            st.caption(f"Album status: **{'Published' if selected_album['published'] else 'Draft'}**")

    st.divider()
    st.subheader("Public Gallery")
    published = [a for a in idx["albums"] if a.get("published")]
    if not published:
        st.info("No published albums yet."); return
    for album in sorted(published, key=lambda a: a.get("event_date",""), reverse=True):
        with st.expander(f"📁 {album['title']} — {album.get('event_date','')}", expanded=False):
            if album.get("description"): st.write(album["description"])
            folder = os.path.join(PR_STORAGE_DIR, album["slug"])
            imgs = [i for i in album["items"] if i["type"] == "image"]
            vids = [i for i in album["items"] if i["type"] == "video"]
            if imgs:
                st.write("**Photos**")
                img_paths = [os.path.join(folder, i["filename"]) for i in imgs]
                for i in range(0, len(img_paths), 3):
                    cols = st.columns(3)
                    for c, p in zip(cols, img_paths[i:i+3]):
                        try: c.image(p, use_column_width=True)
                        except Exception: c.write(os.path.basename(p))
            if vids:
                st.write("**Videos**")
                for v in vids:
                    vid_path = os.path.join(folder, v["filename"])
                    try: st.video(vid_path)
                    except Exception: st.write(os.path.basename(vid_path))

# ==================== CALENDAR TAB ====================
def parse_ics_basic(text: str):
    """Minimal ICS parser for DTSTART/DTEND/SUMMARY/LOCATION."""
    events, cur = [], {}
    for raw in text.splitlines():
        line = raw.strip()
        if line == "BEGIN:VEVENT":
            cur = {}
        elif line == "END:VEVENT":
            if "DTSTART" in cur and "SUMMARY" in cur:
                start = dtparser.parse(cur.get("DTSTART"))
                end = dtparser.parse(cur.get("DTEND")) if cur.get("DTEND") else (start + timedelta(hours=1))
                events.append({"start": start, "end": end, "summary": cur.get("SUMMARY",""), "location": cur.get("LOCATION","")})
            cur = {}
        else:
            if ":" in line:
                key, val = line.split(":", 1)
                key = key.split(";")[0]
                cur[key] = val
    return events

def render_calendar_tab():
    st.markdown("## Calendar")
    ics_url = st.session_state.calendar_ics_url.strip()
    if not ics_url:
        st.info("Paste a Google Calendar **public ICS** link in the sidebar.")
        return
    try:
        ics_text = cached_fetch_ics(ics_url, st.session_state.refresh_token)
        events = parse_ics_basic(ics_text)
    except Exception as e:
        st.error(f"Failed to load ICS: {e}")
        return
    now = datetime.now(timezone.utc); end = now + timedelta(days=90)
    def to_utc(dt): return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    filtered = []
    for ev in events:
        s = to_utc(ev["start"])
        if now <= s <= end:
            filtered.append({"Date": s.strftime("%Y-%m-%d"), "Start": s.strftime("%I:%M %p"), "Title": ev["summary"], "Location": ev.get("location","")})
    if not filtered:
        st.info("No upcoming events found in the next 3 months."); return
    df = pd.DataFrame(filtered).sort_values(["Date","Start"])
    st.dataframe(df, use_container_width=True, hide_index=True, height=height_for_full_dataframe(df))

# ==================== GPA TAB (from Grades) ====================
def render_gpa_tab(api_url: str, headers: dict, sheets_list: list[str], cache_bust: int):
    st.markdown("## GPA")

    grades_sheet = find_sheet_name(sheets_list, "Grades")
    if not grades_sheet:
        st.info("Could not find a **Grades** sheet."); return

    try:
        df = cached_get_sheet_df(api_url, grades_sheet, headers, cache_bust)
    except Exception as e:
        st.error(f"Failed to load Grades: {e}")
        return

    if df.empty:
        st.info("Grades sheet is empty."); return

    cols = {norm(c): c for c in df.columns}
    cum_aliases = ["cumulative gpa", "cumulative", "cum gpa", "overall gpa", "cumulative average gpa", "cuml gpa"]
    sem_aliases = ["semester gpa", "term gpa", "sem gpa", "current semester gpa", "gpa (semester)", "current gpa"]

    cum_col = next((cols[a] for a in cum_aliases if a in cols), None)
    if not cum_col:
        for k, v in cols.items():
            if "cumul" in k:
                cum_col = v; break

    sem_col = next((cols[a] for a in sem_aliases if a in cols), None)
    if not sem_col:
        for k, v in cols.items():
            if "sem" in k or "term" in k:
                sem_col = v; break
    if not sem_col:
        for k, v in cols.items():
            if k == "gpa" or k.endswith(" gpa"):
                sem_col = v; break

    cum_avg = None
    if cum_col:
        s = df[cum_col].map(first_numeric).dropna()
        cum_avg = float(s.mean()) if not s.empty else None

    sem_avg = None
    if sem_col:
        s = df[sem_col].map(first_numeric).dropna()
        sem_avg = float(s.mean()) if not s.empty else None

    st.markdown(
        """
        <style>
          .gpa-kpi { text-align:center; }
          .gpa-label { font-size:.95rem; opacity:.75; margin:.25rem 0 .1rem 0; }
          .gpa-value { font-size:2.4rem; font-weight:800; margin:0 0 1.2rem 0; }
        </style>
        """,
        unsafe_allow_html=True,
    )

    c1, c2 = st.columns(2)
    with c1:
        st.markdown('<div class="gpa-kpi gpa-label">Cumulative Average GPA</div>', unsafe_allow_html=True)
        st.markdown(f'<div class="gpa-kpi gpa-value">{f"{cum_avg:.2f}" if cum_avg is not None else "—"}</div>', unsafe_allow_html=True)
    with c2:
        st.markdown('<div class="gpa-kpi gpa-label">Average Semester GPA</div>', unsafe_allow_html=True)
        st.markdown(f'<div class="gpa-kpi gpa-value">{f"{sem_avg:.2f}" if sem_avg is not None else "—"}</div>', unsafe_allow_html=True)

    with st.expander("Debug (column matches)"):
        st.write({"grades_sheet": grades_sheet, "cumulative_col": cum_col, "semester_col": sem_col})

# ==================== TAB ORDER ====================
# Desired: Home, Calendar, Brother Info, Rush, PR, GPA, House, Finances, Grades, Points
ordered_tabs = []
ordered_tabs += ["Home", "Calendar"]

brother = find_sheet_name(visible_sheets, "Brother Info", "brother_info", "brother-information")
rush    = find_sheet_name(visible_sheets, "Rush")
house   = find_sheet_name(visible_sheets, "House")
fin     = find_sheet_name(visible_sheets, "Finances")
grades  = find_sheet_name(visible_sheets, "Grades")
points  = find_sheet_name(visible_sheets, "Points")

if brother: ordered_tabs.append(brother)
if rush:    ordered_tabs.append(rush)

ordered_tabs += ["PR", "GPA"]

if house:   ordered_tabs.append(house)
if fin:     ordered_tabs.append(fin)
if grades:  ordered_tabs.append(grades)
if points:  ordered_tabs.append(points)

# Append any other sheets not explicitly ordered
listed = set(ordered_tabs)
for s in visible_sheets:
    if s not in listed:
        ordered_tabs.append(s)

# ==================== RENDER TABS ====================
tab_ids = ordered_tabs[:]  # internal IDs
tab_labels = [display_label_for(t) for t in tab_ids]  # visible labels (🔒 if protected)
tab_objs = st.tabs(tab_labels)

for tab_id, tab in zip(tab_ids, tab_objs):
    with tab:
        # Gate protected tabs
        if not require_unlock(tab_id):
            continue

        # Custom tabs
        if tab_id == "Home":
            render_home(api_url, api_headers, sheets, st.session_state.refresh_token); continue
        if tab_id == "Calendar":
            render_calendar_tab(); continue
        if tab_id == "PR":
            render_pr_tab(); continue
        if tab_id == "GPA":
            render_gpa_tab(api_url, api_headers, sheets, st.session_state.refresh_token); continue

        # Sheet-backed tabs
        try:
            df = cached_get_sheet_df(api_url, tab_id, api_headers, st.session_state.refresh_token)
        except Exception as e:
            st.error(f"Failed to load sheet '{tab_id}': {e}")
            continue

        if norm(tab_id) == "finances":
            finances_dashboard(df, key_prefix=f"fin-{tab_id}")
        else:
            simple_table(tab_id, df)
