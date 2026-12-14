import os
import json
from datetime import datetime, timedelta
import pandas as pd
import requests
import gradio as gr
from google import genai
from google.genai import types

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
DEFAULT_CLIENT_ID = "1106974573"

INDEX_CONFIG = {
    "NIFTY": {"sec_id": 13, "seg": "IDX_I", "nse_sym": "NIFTY", "step": 50, "lot": 65, "default_spot": 25867, "base_ltp": 155.0},
    "BANKNIFTY": {"sec_id": 25, "seg": "IDX_I", "nse_sym": "BANKNIFTY", "step": 100, "lot": 30, "default_spot": 64110, "base_ltp": 340.0},
    "SENSEX": {"sec_id": 51, "seg": "IDX_I", "nse_sym": None, "step": 100, "lot": 20, "default_spot": 84344, "base_ltp": 420.0},
}

def fetch_nse_fallback_spot(nse_sym):
    if not nse_sym:
        return None
    try:
        s = requests.Session()
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Accept": "application/json, text/plain, */*",
            "Referer": "https://www.nseindia.com/"
        }
        s.get("https://www.nseindia.com", headers=headers, timeout=4)
        r = s.get("https://www.nseindia.com/api/allIndices", headers=headers, timeout=5)
        if r.status_code == 200:
            target = "NIFTY 50" if nse_sym == "NIFTY" else "NIFTY BANK"
            for item in r.json().get("data", []):
                if item.get("index") == target:
                    return float(item.get("last"))
    except Exception:
        pass
    return None


def fetch_dhan_auto_market(token, client_id, index_name, strike_input):
    cfg = INDEX_CONFIG[index_name]
    spot = cfg["default_spot"]
    step = cfg["step"]
    final_strike = int(strike_input) if strike_input and int(strike_input) > 0 else round(spot / step) * step

    pcr = 1.05
    ce_ltp = cfg["base_ltp"]
    pe_ltp = round(cfg["base_ltp"] * 0.96, 2)
    ce_delta, pe_delta = 0.52, -0.48
    ce_theta, pe_theta = round(-cfg["base_ltp"] * 0.16, 1), round(-cfg["base_ltp"] * 0.15, 1)
    expiry = (datetime.now() + timedelta(days=(3 - datetime.now().weekday()) % 7)).strftime("%Y-%m-%d")
    source_mode = "DEMO FALLBACK"
    debug_msg = ""

    cid = (client_id or DEFAULT_CLIENT_ID).strip()

    if token and len(token.strip()) > 15:
        headers = {
            "access-token": token.strip(),
            "client-id": cid,
            "Content-Type": "application/json",
            "Accept": "application/json"
        }

        try:
            ltp_url = "https://api.dhan.co/v2/marketfeed/ltp"
            r = requests.post(ltp_url, headers=headers, json={cfg["seg"]: [cfg["sec_id"]]}, timeout=5)
            if r.status_code == 200:
                res_json = r.json()
                data = res_json.get("data", {}).get(cfg["seg"], {})
                fetched_spot = data.get(str(cfg["sec_id"]), {}).get("last_price")
                if fetched_spot:
                    spot = float(fetched_spot)
                    final_strike = int(strike_input) if strike_input and int(strike_input) > 0 else round(spot / step) * step
                    source_mode = "DHAN LIVE"
                else:
                    debug_msg = f"Dhan LTP Empty: {res_json.get('remarks', 'Check Data API')}"
            else:
                debug_msg = f"Dhan API {r.status_code}: {r.text[:80]}"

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
                    ce_leg = oc_map.get(strike_key, {}).get("ce", {})
                    pe_leg = oc_map.get(strike_key, {}).get("pe", {})
                    if ce_leg.get("last_price"):
                        ce_ltp = float(ce_leg["last_price"])
                        ce_delta = round(float(ce_leg.get("greeks", {}).get("delta", ce_delta)), 2)
                        ce_theta = round(float(ce_leg.get("greeks", {}).get("theta", ce_theta)), 1)
                    if pe_leg.get("last_price"):
                        pe_ltp = float(pe_leg["last_price"])
                        pe_delta = round(float(pe_leg.get("greeks", {}).get("delta", pe_delta)), 2)
                        pe_theta = round(float(pe_leg.get("greeks", {}).get("theta", pe_theta)), 1)
                    source_mode = "DHAN LIVE"
                    debug_msg = ""
        except Exception as e:
            debug_msg = f"Conn Err: {str(e)[:60]}"
    else:
        debug_msg = "Dhan Token रिकामा किंवा चुकीचा आहे"

    if source_mode != "DHAN LIVE":
        nse_spot = fetch_nse_fallback_spot(cfg["nse_sym"])
        if nse_spot:
            spot = nse_spot
            final_strike = int(strike_input) if strike_input and int(strike_input) > 0 else round(spot / step) * step
            source_mode = "NSE LIVE SPOT"
        diff = spot - final_strike
        ce_ltp = round(max(0.0, diff) + cfg["base_ltp"] * max(0.3, 1.0 - abs(diff) / (step * 8)), 2)
        pe_ltp = round(max(0.0, -diff) + cfg["base_ltp"] * max(0.3, 1.0 - abs(diff) / (step * 8)), 2)

    return {
        "spot": round(spot, 2),
        "strike": final_strike,
        "pcr": pcr,
        "ce_ltp": ce_ltp,
        "pe_ltp": pe_ltp,
        "ce_delta": ce_delta,
        "pe_delta": pe_delta,
        "ce_theta": ce_theta,
        "pe_theta": pe_theta,
        "expiry": expiry,
        "qty_per_lot": cfg["lot"],
        "mode": source_mode,
        "debug": debug_msg
    }


def generate_auto_trade(dhan_token, dhan_client_id, index_name, strike_price, lots, auto_refresh, sound_alert):
    if not dhan_token or len(dhan_token.strip()) < 15:
        return """
        <div style="background:#111827; border:1px solid #334155; border-radius:14px; padding:18px; text-align:center; color:#cbd5e1; max-width:440px; margin:0 auto;">
          🔐 कृपया वरच्या बॉक्समध्ये तुमचा <b>Dhan Daily Access Token</b> पेस्ट करा आणि <b>AUTO SCAN</b> दाबा.
        </div>
        """

    lots = max(1, int(lots or 1))
    mkt = fetch_dhan_auto_market(dhan_token, dhan_client_id, index_name, strike_price)
    total_qty = lots * mkt["qty_per_lot"]
    now_str = datetime.now().strftime("%I:%M:%S %p")

    if mkt["pcr"] >= 1.05:
        chosen_type = "CE"
        ltp, delta, theta = mkt["ce_ltp"], mkt["ce_delta"], mkt["ce_theta"]
        action_badge = "BUY CE NOW"
        badge_bg = "linear-gradient(90deg, #00c853, #64dd17)"
        ai_summary = f"PCR ({mkt['pcr']}) Bullish आहे. {index_name} {mkt['strike']} CE सेटअप सक्रिय."
    elif mkt["pcr"] <= 0.85:
        chosen_type = "PE"
        ltp, delta, theta = mkt["pe_ltp"], mkt["pe_delta"], mkt["pe_theta"]
        action_badge = "BUY PE NOW"
        badge_bg = "linear-gradient(90deg, #ff1744, #ff5252)"
        ai_summary = f"PCR ({mkt['pcr']}) Bearish आहे. {index_name} {mkt['strike']} PE सेटअप सक्रिय."
    else:
        chosen_type = "PE" if mkt["spot"] < mkt["strike"] else "CE"
        ltp = mkt["pe_ltp"] if chosen_type == "PE" else mkt["ce_ltp"]
        delta = mkt["pe_delta"] if chosen_type == "PE" else mkt["ce_delta"]
        theta = mkt["pe_theta"] if chosen_type == "PE" else mkt["ce_theta"]
        action_badge = "WAIT / NO TRADE"
        badge_bg = "linear-gradient(90deg, #ff6d00, #ffab00)"
        ai_summary = f"PCR ({mkt['pcr']}) न्यूट्रल/साइडवेज आहे. स्पष्ट ब्रेकआऊटची वाट पहा."

    entry_price = round(ltp)
    sl_price = round(entry_price * 0.91)
    t1_price = round(entry_price * 1.08)
    t2_price = round(entry_price * 1.16)

    if GEMINI_API_KEY:
        prompt = f"""
        You are NEHA TRADER PRO, an institutional Indian Index Options analyst.
        Automatically decide BUY CE, BUY PE, or WAIT / NO TRADE from this market snapshot.
        Return ONLY valid JSON:
        - Index: {index_name} | Spot: {mkt['spot']} | Strike: {mkt['strike']} | PCR: {mkt['pcr']}
        - CE LTP: ₹{mkt['ce_ltp']} (Delta: {mkt['ce_delta']}, Theta: {mkt['ce_theta']})
        - PE LTP: ₹{mkt['pe_ltp']} (Delta: {mkt['pe_delta']}, Theta: {mkt['pe_theta']})

        JSON format:
        {{
          "option_type": "CE" or "PE",
          "action": "BUY CE NOW" or "BUY PE NOW" or "WAIT / NO TRADE",
          "entry": number,
          "sl": number,
          "t1": number,
          "t2": number,
          "analysis": "2 crisp lines in Marathi+English explaining CE/PE decision, PCR & trap check."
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
            chosen_type = parsed.get("option_type", chosen_type).upper()
            action_badge = parsed.get("action", action_badge)
            entry_price = round(float(parsed.get("entry", entry_price)))
            sl_price = round(float(parsed.get("sl", sl_price)))
            t1_price = round(float(parsed.get("t1", t1_price)))
            t2_price = round(float(parsed.get("t2", t2_price)))
            ai_summary = parsed.get("analysis", ai_summary)
            delta = mkt["ce_delta"] if chosen_type == "CE" else mkt["pe_delta"]
            theta = mkt["ce_theta"] if chosen_type == "CE" else mkt["pe_theta"]
            if "WAIT" in action_badge.upper() or "NO" in action_badge.upper():
                badge_bg = "linear-gradient(90deg, #ff6d00, #ffab00)"
            elif chosen_type == "PE":
                badge_bg = "linear-gradient(90deg, #ff1744, #ff5252)"
            else:
                badge_bg = "linear-gradient(90deg, #00c853, #64dd17)"
        except Exception:
            pass

    is_buy_signal = ("BUY" in action_badge.upper()) and ("WAIT" not in action_badge.upper())
    bell_script = ""
    bell_banner = ""
    if sound_alert and is_buy_signal:
        bell_banner = '<div style="background:#14532d; color:#86efac; font-size:11px; font-weight:700; padding:6px; border-radius:8px; text-align:center; margin-bottom:10px;">🔔 LIVE TRADE ALERT BELL TRIGGERED!</div>'
        bell_script = """
        <script>
        (function() {
            try {
                const ctx = new (window.AudioContext || window.webkitAudioContext)();
                [880, 1174].forEach((freq, idx) => {
                    const osc = ctx.createOscillator();
                    const gain = ctx.createGain();
                    osc.type = 'sine';
                    osc.frequency.setValueAtTime(freq, ctx.currentTime + idx * 0.22);
                    gain.gain.setValueAtTime(0.35, ctx.currentTime + idx * 0.22);
                    gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + idx * 0.22 + 0.45);
                    osc.connect(gain);
                    gain.connect(ctx.destination);
                    osc.start(ctx.currentTime + idx * 0.22);
                    osc.stop(ctx.currentTime + idx * 0.22 + 0.45);
                });
            } catch (e) {}
        })();
        </script>
        """

    opt_color = "#00e676" if chosen_type == "CE" else "#ff5252"
    btn_text_color = "#ffffff" if "PE" in action_badge and "WAIT" not in action_badge else "#052e16"
    debug_html = f'<div style="font-size:11px; color:#fbbf24; margin-top:4px;">⚠️ {mkt["debug"]}</div>' if mkt["debug"] else ""
    auto_badge = "🔄 AUTO-SCAN ON (60s)" if auto_refresh else "⏸️ MANUAL MODE"

    html_dashboard = f"""
    {bell_script}
    <div style="font-family: 'Segoe UI', Roboto, sans-serif; max-width: 440px; margin: 0 auto; color: #f8fafc;">
      {bell_banner}
      
      <!-- LIVE TICKER STRIP -->
      <div style="background: #0d131f; border: 1px solid #1e293b; border-radius: 14px; padding: 14px 16px; margin-bottom: 14px;">
        <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 8px;">
          <span style="background: #0284c7; color: #fff; font-weight: 800; font-size: 12px; padding: 4px 10px; border-radius: 6px;">
            LIVE {index_name}
          </span>
          <span style="font-size: 24px; font-weight: 800; color: #38bdf8;">{mkt['spot']}</span>
          <span style="font-size: 14px; color: #cbd5e1;">PCR: <b style="color: #fff;">{mkt['pcr']}</b></span>
        </div>
        <div style="font-size: 13px; color: #94a3b8; margin-bottom: 6px;">
          Delta: <b style="color: #f8fafc;">{delta}</b> &nbsp;&nbsp; Theta: <b style="color: #f87171;">{theta}</b>
        </div>
        <div style="font-size: 12px; color: #38bdf8; font-weight: 600;">
          ⏰ {now_str} • Exp: {mkt['expiry']} ({mkt['mode']})
        </div>
        <div style="font-size: 11px; color: #10b981; margin-top: 4px; font-weight: 700;">
          {auto_badge}
        </div>
        {debug_html}
      </div>

      <!-- AUTO SELECTED STRIKE CARD -->
      <div style="background: #111827; border: 1px solid #1f2937; border-radius: 16px; padding: 18px; margin-bottom: 14px;">
        <div style="font-size: 11px; letter-spacing: 1.2px; color: #9ca3af; font-weight: 700;">
          AI AUTO-SELECTED TRADE
        </div>
        <div style="font-size: 26px; font-weight: 900; color: #ffffff; margin: 6px 0;">
          {index_name} {mkt['strike']} <span style="color: {opt_color};">{chosen_type}</span>
        </div>
        <div style="font-size: 13px; color: #9ca3af; margin-bottom: 14px;">
          • Qty: <b style="color: #e5e7eb;">{total_qty}</b> ({lots} Lot)
        </div>
        <div style="background: {badge_bg}; color: {btn_text_color}; font-weight: 900; text-align: center; padding: 11px; border-radius: 10px; font-size: 16px;">
          {action_badge}
        </div>
      </div>

      <!-- ENTRY CARD -->
      <div style="background: linear-gradient(180deg, #0c2d57 0%, #091d36 100%); border-top: 3px solid #38bdf8; border-radius: 14px; padding: 16px; text-align: center; margin-bottom: 12px;">
        <div style="font-size: 11px; font-weight: 800; letter-spacing: 1.5px; color: #7dd3fc;">ENTRY</div>
        <div style="font-size: 32px; font-weight: 900; color: #ffffff; margin-top: 4px;">₹ {entry_price}</div>
      </div>

      <!-- STOP LOSS CARD -->
      <div style="background: linear-gradient(180deg, #451015 0%, #290a0d 100%); border-top: 3px solid #ef4444; border-radius: 14px; padding: 16px; text-align: center; margin-bottom: 12px;">
        <div style="font-size: 11px; font-weight: 800; letter-spacing: 1.5px; color: #fca5a5;">STOP LOSS</div>
        <div style="font-size: 32px; font-weight: 900; color: #ffffff; margin-top: 4px;">₹ {sl_price}</div>
      </div>

      <!-- TARGET 1 CARD -->
      <div style="background: linear-gradient(180deg, #063b22 0%, #042415 100%); border-top: 3px solid #10b981; border-radius: 14px; padding: 16px; text-align: center; margin-bottom: 12px;">
        <div style="font-size: 11px; font-weight: 800; letter-spacing: 1.5px; color: #6ee7b7;">TARGET 1</div>
        <div style="font-size: 32px; font-weight: 900; color: #ffffff; margin-top: 4px;">₹ {t1_price}</div>
      </div>

      <!-- TARGET 2 CARD -->
      <div style="background: linear-gradient(180deg, #063b22 0%, #042415 100%); border-top: 3px solid #10b981; border-radius: 14px; padding: 16px; text-align: center; margin-bottom: 14px;">
        <div style="font-size: 11px; font-weight: 800; letter-spacing: 1.5px; color: #6ee7b7;">TARGET 2</div>
        <div style="font-size: 32px; font-weight: 900; color: #ffffff; margin-top: 4px;">₹ {t2_price}</div>
      </div>

      <!-- ANALYSIS -->
      <div style="background: #111827; border: 1px solid #1f2937; border-radius: 14px; padding: 14px 16px;">
        <div style="font-size: 12px; font-weight: 800; color: #c084fc; margin-bottom: 6px;">
          🧠 NEHA TRADER PRO ANALYSIS
        </div>
        <div style="font-size: 13px; color: #e2e8f0; line-height: 1.5;">
          {ai_summary}
        </div>
      </div>

    </div>
    """
    return html_dashboard


def timer_tick(dhan_token, dhan_client_id, index_name, strike_price, lots, auto_refresh, sound_alert):
    if not auto_refresh or not dhan_token or len(dhan_token.strip()) < 15:
        return gr.update()
    return generate_auto_trade(dhan_token, dhan_client_id, index_name, strike_price, lots, auto_refresh, sound_alert)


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
            <p>Auto CE/PE AI Engine • 60s Live Auto-Refresh • Sound Bell Alerts</p>
        </div>
        """
    )

    with gr.Group():
        with gr.Row():
            dhan_token = gr.Textbox(
                label="🔐 Dhan Daily Access Token",
                type="password",
                placeholder="Paste Dhan Token"
            )
            dhan_client_id = gr.Textbox(
                value="1106974573",
                label="🆔 Dhan Client ID"
            )

        with gr.Row():
            index_name = gr.Dropdown(
                ["NIFTY", "BANKNIFTY", "SENSEX"],
                value="NIFTY",
                label="📈 Index"
            )
            strike_price = gr.Number(
                value=0,
                label="🎯 Strike (0 = Auto ATM)"
            )
            lots = gr.Number(
                value=1,
                minimum=1,
                step=1,
                label="📦 Lots"
            )

        with gr.Row():
            auto_refresh = gr.Checkbox(value=True, label="🔄 Auto-Scan (Every 60s)")
            sound_alert = gr.Checkbox(value=True, label="🔔 Sound Bell Alert")

    scan_btn = gr.Button("🚀 AUTO SCAN LIVE MARKET (CE / PE)", elem_classes="scan-btn")
    output_ui = gr.HTML()

    scan_btn.click(
        fn=generate_auto_trade,
        inputs=[dhan_token, dhan_client_id, index_name, strike_price, lots, auto_refresh, sound_alert],
  
