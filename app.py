import os
import json
from datetime import datetime, timedelta
import pandas as pd
import requests
import gradio as gr
from google import genai
from google.genai import types

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()

INDEX_CONFIG = {
    "NIFTY": {"sec_id": 13, "seg": "IDX_I", "step": 50, "lot": 65, "default_spot": 25920, "base_ltp": 165.0},
    "BANKNIFTY": {"sec_id": 25, "seg": "IDX_I", "step": 100, "lot": 30, "default_spot": 55400, "base_ltp": 340.0},
    "SENSEX": {"sec_id": 51, "seg": "IDX_I", "step": 100, "lot": 20, "default_spot": 84500, "base_ltp": 420.0},
}

def fetch_dhan_live_data(token, index_name, strike_input, opt_type):
    cfg = INDEX_CONFIG[index_name]
    spot = cfg["default_spot"]
    step = cfg["step"]
    final_strike = int(strike_input) if strike_input and int(strike_input) > 0 else round(spot / step) * step

    # Dynamic realistic premium calculation based on Index & ITM/ATM/OTM distance
    diff = (spot - final_strike) if opt_type == "CE" else (final_strike - spot)
    intrinsic = max(0.0, diff)
    time_value = cfg["base_ltp"] * max(0.25, 1.0 - (abs(diff) / (step * 8)))
    ltp = round(intrinsic + time_value, 2)

    pcr = 1.15
    delta = round(min(0.92, max(0.18, 0.52 + (diff / (step * 6)))), 2)
    if opt_type == "PE":
        delta = -delta
    theta = round(-cfg["base_ltp"] * 0.16, 1)
    expiry = (datetime.now() + timedelta(days=(3 - datetime.now().weekday()) % 7)).strftime("%Y-%m-%d")
    source_mode = "MARKET CLOSED / DEMO"

    if token and len(token.strip()) > 15:
        headers = {
            "access-token": token.strip(),
            "Content-Type": "application/json",
            "Accept": "application/json"
        }
        try:
            ltp_url = "https://api.dhan.co/v2/marketfeed/ltp"
            payload = {cfg["seg"]: [cfg["sec_id"]]}
            r = requests.post(ltp_url, headers=headers, json=payload, timeout=5)
            if r.status_code == 200:
                data = r.json().get("data", {}).get(cfg["seg"], {})
                fetched_spot = data.get(str(cfg["sec_id"]), {}).get("last_price")
                if fetched_spot:
                    spot = float(fetched_spot)
                    final_strike = int(strike_input) if strike_input and int(strike_input) > 0 else round(spot / step) * step
                    source_mode = "DHAN LIVE"

            exp_url = "https://api.dhan.co/v2/optionchain/expirylist"
            r_exp = requests.post(exp_url, headers=headers, json={"UnderlyingScrip": cfg["sec_id"], "UnderlyingSeg": cfg["seg"]}, timeout=5)
            if r_exp.status_code == 200:
                exp_list = r_exp.json().get("data", [])
                if exp_list:
                    expiry = exp_list[0]

            oc_url = "https://api.dhan.co/v2/optionchain"
            r_oc = requests.post(oc_url, headers=headers, json={"UnderlyingScrip": cfg["sec_id"], "UnderlyingSeg": cfg["seg"], "Expiry": expiry}, timeout=6)
            if r_oc.status_code == 200:
                oc_data = r_oc.json().get("data", {})
                if oc_data.get("last_price"):
                    spot = float(oc_data["last_price"])
                    final_strike = int(strike_input) if strike_input and int(strike_input) > 0 else round(spot / step) * step
                oc_map = oc_data.get("oc", {})
                if oc_map:
                    total_ce_oi, total_pe_oi = 0, 0
                    for k, v in oc_map.items():
                        total_ce_oi += v.get("ce", {}).get("oi", 0)
                        total_pe_oi += v.get("pe", {}).get("oi", 0)
                    if total_ce_oi > 0:
                        pcr = round(total_pe_oi / total_ce_oi, 2)

                    strike_key = f"{final_strike:.6f}"
                    leg_key = "ce" if opt_type == "CE" else "pe"
                    leg = oc_map.get(strike_key, {}).get(leg_key, {})
                    if leg and leg.get("last_price"):
                        ltp = float(leg["last_price"])
                        greeks = leg.get("greeks", {})
                        if greeks.get("delta") is not None:
                            delta = round(float(greeks["delta"]), 2)
                        if greeks.get("theta") is not None:
                            theta = round(float(greeks["theta"]), 1)
                        source_mode = "DHAN LIVE"
        except Exception:
            pass

    return {
        "spot": round(spot, 2),
        "strike": final_strike,
        "pcr": pcr,
        "delta": delta,
        "theta": theta,
        "ltp": round(ltp, 2),
        "expiry": expiry,
        "qty_per_lot": cfg["lot"],
        "mode": source_mode
    }


def generate_pro_signal(dhan_token, index_name, strike_price, opt_type, lots):
    lots = max(1, int(lots or 1))
    mkt = fetch_dhan_live_data(dhan_token, index_name, strike_price, opt_type)
    total_qty = lots * mkt["qty_per_lot"]
    now_str = datetime.now().strftime("%I:%M:%S %p")

    entry_price = round(mkt["ltp"])
    sl_price = round(entry_price * 0.91)
    t1_price = round(entry_price * 1.08)
    t2_price = round(entry_price * 1.16)
    action_badge = "BUY NOW"
    badge_bg = "linear-gradient(90deg, #00c853, #64dd17)"
    ai_summary = f"{index_name} {mkt['strike']} {opt_type} सेटअप तयार आहे. Strict SL ₹{sl_price} पाळा आणि T1 नंतर SL कॉस्टवर आणा."

    if GEMINI_API_KEY:
        prompt = f"""
        You are NEHA TRADER PRO, an institutional Indian Index Options analyst.
        Analyze this snapshot and return ONLY valid JSON (no markdown):
        - Index: {index_name} | Spot: {mkt['spot']} | Selected: {mkt['strike']} {opt_type}
        - Option LTP: ₹{mkt['ltp']} | PCR: {mkt['pcr']} | Delta: {mkt['delta']} | Theta: {mkt['theta']}
        - Mode: {mkt['mode']}

        JSON keys required:
        {{
          "action": "BUY NOW" or "WAIT / NO TRADE",
          "entry": {entry_price},
          "sl": number (around 8-10% below entry),
          "t1": number (around 7-9% above entry),
          "t2": number (around 14-18% above entry),
          "analysis": "2 crisp bullet points in Marathi+English explaining PCR, Delta/Theta decay, and key support/resistance trap check."
        }}
        """
        try:
            client = genai.Client(api_key=GEMINI_API_KEY)
            resp = client.models.generate_content(
                model="gemini-2.5-flash",
                contents=prompt,
                config=types.GenerateContentConfig(temperature=0.15)
            )
            raw = resp.text.strip().replace("```json", "").replace("```", "").strip()
            parsed = json.loads(raw)
            action_badge = parsed.get("action", action_badge)
            entry_price = round(float(parsed.get("entry", entry_price)))
            sl_price = round(float(parsed.get("sl", sl_price)))
            t1_price = round(float(parsed.get("t1", t1_price)))
            t2_price = round(float(parsed.get("t2", t2_price)))
            ai_summary = parsed.get("analysis", ai_summary)
            if "WAIT" in action_badge.upper() or "NO" in action_badge.upper():
                badge_bg = "linear-gradient(90deg, #ff6d00, #ffab00)"
        except Exception:
            pass

    opt_color = "#00e676" if opt_type == "CE" else "#ff5252"

    html_dashboard = f"""
    <div style="font-family: 'Segoe UI', Roboto, sans-serif; max-width: 440px; margin: 0 auto; color: #f8fafc;">
      
      <!-- LIVE TICKER STRIP -->
      <div style="background: #0d131f; border: 1px solid #1e293b; border-radius: 14px; padding: 14px 16px; margin-bottom: 14px;">
        <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 8px;">
          <span style="background: #0284c7; color: #fff; font-weight: 800; font-size: 12px; padding: 4px 10px; border-radius: 6px; letter-spacing: 0.5px;">
            LIVE {index_name}
          </span>
          <span style="font-size: 24px; font-weight: 800; color: #38bdf8;">{int(mkt['spot'])}</span>
          <span style="font-size: 14px; color: #cbd5e1;">PCR: <b style="color: #fff;">{mkt['pcr']}</b></span>
        </div>
        <div style="font-size: 13px; color: #94a3b8; margin-bottom: 6px;">
          Delta: <b style="color: #f8fafc;">{mkt['delta']}</b> &nbsp;&nbsp; Theta: <b style="color: #f87171;">{mkt['theta']}</b>
        </div>
        <div style="font-size: 12px; color: #64748b;">
          ⏰ {now_str} • Exp: {mkt['expiry']} ({mkt['mode']})
        </div>
      </div>

      <!-- SELECTED STRIKE CARD -->
      <div style="background: #111827; border: 1px solid #1f2937; border-radius: 16px; padding: 18px; margin-bottom: 14px;">
        <div style="font-size: 11px; letter-spacing: 1.2px; color: #9ca3af; font-weight: 700; text-transform: uppercase;">
          SELECTED STRIKE
        </div>
        <div style="font-size: 26px; font-weight: 900; color: #ffffff; margin: 6px 0;">
          {index_name} {mkt['strike']} <span style="color: {opt_color};">{opt_type}</span>
        </div>
        <div style="font-size: 13px; color: #9ca3af; margin-bottom: 14px;">
          • Qty: <b style="color: #e5e7eb;">{total_qty}</b> ({lots} Lot)
        </div>
        <div style="background: {badge_bg}; color: #052e16; font-weight: 900; text-align: center; padding: 11px; border-radius: 10px; font-size: 16px; letter-spacing: 0.8px; box-shadow: 0 4px 14px rgba(0,200,83,0.3);">
          {action_badge}
        </div>
      </div>

      <!-- ENTRY CARD (BLUE) -->
      <div style="background: linear-gradient(180deg, #0c2d57 0%, #091d36 100%); border-top: 3px solid #38bdf8; border-radius: 14px; padding: 16px; text-align: center; margin-bottom: 12px;">
        <div style="font-size: 11px; font-weight: 800; letter-spacing: 1.5px; color: #7dd3fc;">ENTRY</div>
        <div style="font-size: 32px; font-weight: 900; color: #ffffff; margin-top: 4px;">₹ {entry_price}</div>
      </div>

      <!-- STOP LOSS CARD (RED) -->
      <div style="background: linear-gradient(180deg, #451015 0%, #290a0d 100%); border-top: 3px solid #ef4444; border-radius: 14px; padding: 16px; text-align: center; margin-bottom: 12px;">
        <div style="font-size: 11px; font-weight: 800; letter-spacing: 1.5px; color: #fca5a5;">STOP LOSS</div>
        <div style="font-size: 32px; font-weight: 900; color: #ffffff; margin-top: 4px;">₹ {sl_price}</div>
      </div>

      <!-- TARGET 1 CARD (GREEN) -->
      <div style="background: linear-gradient(180deg, #063b22 0%, #042415 100%); border-top: 3px solid #10b981; border-radius: 14px; padding: 16px; text-align: center; margin-bottom: 12px;">
        <div style="font-size: 11px; font-weight: 800; letter-spacing: 1.5px; color: #6ee7b7;">TARGET 1</div>
        <div style="font-size: 32px; font-weight: 900; color: #ffffff; margin-top: 4px;">₹ {t1_price}</div>
      </div>

      <!-- TARGET 2 CARD (GREEN) -->
      <div style="background: linear-gradient(180deg, #063b22 0%, #042415 100%); border-top: 3px solid #10b981; border-radius: 14px; padding: 16px; text-align: center; margin-bottom: 14px;">
        <div style="font-size: 11px; font-weight: 800; letter-spacing: 1.5px; color: #6ee7b7;">TARGET 2</div>
        <div style="font-size: 32px; font-weight: 900; color: #ffffff; margin-top: 4px;">₹ {t2_price}</div>
      </div>

      <!-- NEHA TRADER PRO ANALYSIS FOOTER -->
      <div style="background: #111827; border: 1px solid #1f2937; border-radius: 14px; padding: 14px 16px;">
        <div style="font-size: 12px; font-weight: 800; color: #c084fc; letter-spacing: 0.8px; margin-bottom: 6px;">
          🧠 NEHA TRADER PRO ANALYSIS
        </div>
        <div style="font-size: 13px; color: #e2e8f0; line-height: 1.5;">
          {ai_summary}
        </div>
      </div>

    </div>
    """
    return html_dashboard


custom_css = """
body, .gradio-container {
    background-color: #070b14 !important;
    color: #f8fafc !important;
    max-width: 480px !important;
    margin: 0 auto !important;
}
.pro-header {
    background: linear-gradient(135deg, #111827 0%, #1e293b 100%);
    border: 1.5px solid #f59e0b;
    border-radius: 16px;
    padding: 18px 14px;
    text-align: center;
    margin-bottom: 10px;
}
.pro-header h1 {
    color: #fbbf24 !important;
    font-size: 24px !important;
    font-weight: 900 !important;
    margin: 0 0 6px 0 !important;
    letter-spacing: 0.5px;
}
.pro-header p {
    color: #cbd5e1 !important;
    font-size: 12px !important;
    margin: 0 !important;
}
.scan-btn {
    background: linear-gradient(90deg, #ea580c, #f97316) !important;
    color: #ffffff !important;
    font-weight: 900 !important;
    font-size: 15px !important;
    border-radius: 12px !important;
    border: none !important;
    padding: 14px !important;
}
"""

with gr.Blocks(css=custom_css, title="NEHA TRADER PRO") as app:
    gr.HTML(
        """
        <div class="pro-header">
            <h1>👑 NEHA TRADER PRO</h1>
            <p>Live Option Chain • Dynamic Chart Support/Resistance • Institutional AI Signals</p>
        </div>
        """
    )

    with gr.Group():
        with gr.Row():
            dhan_token = gr.Textbox(
                label="🔐 Dhan Daily Access Token",
                type="password",
                placeholder="Paste Dhan Token (or leave blank for Auto Demo)"
            )
            index_name = gr.Dropdown(
                ["NIFTY", "BANKNIFTY", "SENSEX"],
                value="NIFTY",
                label="📈 Index"
            )

        with gr.Row():
            strike_price = gr.Number(
                value=0,
                label="🎯 Strike Price (0 = Auto ATM)"
            )
            opt_type = gr.Radio(
                ["CE", "PE"],
                value="CE",
                label="⚡ Option Type (CE / PE)"
            )

        lots = gr.Number(value=1, minimum=1, step=1, label="📦 Lots")

    scan_btn = gr.Button("🚀 SCAN LIVE MARKET & GENERATE TRADE", elem_classes="scan-btn")

    output_ui = gr.HTML()

    scan_btn.click(
        fn=generate_pro_signal,
        inputs=[dhan_token, index_name, strike_price, opt_type, lots],
        outputs=output_ui
    )

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 7860))
    app.launch(server_name="0.0.0.0", server_port=port)
