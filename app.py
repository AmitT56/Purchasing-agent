import streamlit as st

from pipeline import run_pipeline


st.set_page_config(page_title="סוכן רכש ולוגיסטיקה חכם", layout="centered")
st.title("סוכן רכש ולוגיסטיקה חכם")
st.write("הדבק/י טקסט חופשי בעברית, למשל בקשת רכש עם כמויות ודחיפות.")

st.markdown("**בחירת מטבע להצגת מחירים**")
money_label = st.selectbox(
    "מטבע",
    options=[
        ("ILS (₪)", "ILS"),
        ("USD ($)", "USD"),
        ("EUR (€)", "EUR"),
    ],
    index=0,
    format_func=lambda x: x[0],
)
selected_currency = money_label[1]


@st.cache_data(show_spinner=False)
def run_cached(user_text: str, currency: str):
    # Cache by input text to avoid repeated quota-consuming calls on the same request.
    return run_pipeline(user_text, money_type=currency)

user_text = st.text_area("הכנס/י רשימת רכש כאן", height=160, placeholder="למשל: צריך 20 שקים של מלט דחוף...")

if st.button("חלץ נתונים", type="primary"):
    if not user_text.strip():
        st.error("נא להזין טקסט.")
    else:
        try:
            st.info("מריץ תהליך: חילוץ -> תמחור -> אימות...")
            output = run_cached(user_text, selected_currency)

            st.success("השלב הראשון (חילוץ) הצליח.")
            st.subheader("נתונים שחולצו")
            st.json(output["extracted"])

            st.subheader("תוצאת אימות המחיר")
            validation = output.get("validation", {})
            st.json(validation)

            if validation.get("ok") is True:
                st.subheader("מחירים וזמינות (Top 5)")
                stores = (output.get("pricing") or {}).get("stores", [])
                extracted_items = (output.get("extracted") or {}).get("items", []) or []
                single_item = len(extracted_items) == 1
                # Keep Top 5 after sorting logic in pricing agent.
                top5 = stores[:5]

                # Render as markdown to make store names clickable links.
                header = "| Store | Available | Lead time (days) | Total price | Price per unit | Confidence | Evidence |\n"
                sep = "|---|---|---|---|---|---|---|\n"
                md_rows = []
                currency_symbol = {"ILS": "₪", "USD": "$", "EUR": "€"}
                for s in top5:
                    price_per_unit = None
                    price_conf = None
                    price_evidence = None
                    if single_item and isinstance(s.get("items"), list) and s.get("items"):
                        first = s["items"][0]
                        unit_price = first.get("unit_price")
                        unit = first.get("unit")
                        price_conf = first.get("price_confidence")
                        price_evidence = first.get("price_evidence")
                        if unit_price is not None:
                            currency = s.get("currency") or ""
                            if unit:
                                price_per_unit = f"{unit_price} {currency}/{unit}"
                            else:
                                price_per_unit = f"{unit_price} {currency}"

                    store_name = str(s.get("store", ""))
                    url = s.get("url") or ""
                    # Avoid breaking markdown tables if store name contains '|'
                    store_name = store_name.replace("|", "-")
                    if url and isinstance(url, str) and url.startswith("http"):
                        store_cell = f"[{store_name}]({url})"
                    else:
                        store_cell = store_name

                    available_cell = "Yes" if s.get("available") else "No"
                    lead_cell = s.get("lead_time_days") if s.get("lead_time_days") is not None else "-"
                    currency = s.get("currency") or ""
                    symbol = currency_symbol.get(currency, currency)
                    total_cell = f"{s.get('total_price', '-')}" + (f" {symbol}" if symbol else "")
                    md_rows.append(
                        f"| {store_cell} | {available_cell} | {lead_cell} | {total_cell} | {(price_per_unit or '-')} | {(str(price_conf) if price_conf is not None else '-')} | {(price_evidence or '-')} |"
                    )

                md = header + sep + "\n".join(md_rows)
                st.markdown(md, unsafe_allow_html=False)
            else:
                st.error("האימות נכשל. לא מציגים מחירים.")
        except Exception as e:
            st.error(f"שגיאה בחליצה: {e}")
