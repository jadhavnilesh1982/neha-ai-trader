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
DEFAULT_DHAN_TOKEN = os.environ.get("DHAN_ACCESS_TOKEN", "").strip()

# Telegram Alert Config (Render / Railway Environment Variables मध्ये सेट करा)
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

INDEX_CONFIG = {
    "NIFTY": {"sec_id": 13, "seg": "IDX_I", "nse_sym": "NIFTY", "step": 50, "lot": 65, "default_spot": 25867, "base_ltp": 155.0},
    "BANKNIFTY": {"sec_id": 25, "seg": "IDX_I", "nse_sym": "BANKNIFTY", "step": 100, "lot": 30, "default_spot": 64110, "base_ltp": 340.0},
    "SENSEX": {"sec_id": 51, "seg": "IDX_I", "nse_sym": None, "step": 100, "lot": 20, "default_spot": 84344, "base_ltp": 420.0},
}

def send_telegram_alert(message_html: str):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return
    try:
        url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
        payload = {
            "chat_id": TELEGRAM_CHAT_ID,
            "text": message_html,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        requests.post(url, json=payload, timeout=5)
    except Exception:
        pass


def fetch_spot_trend_ema_vwap(token, client_id, cfg):
    """Dhan 5-min intraday candles वरून EMA 9, EMA 21 आणि VWAP नुसार ट्रेंड काढतो."""
    default_res = {"trend": "UNKNOWN", "ema9": None, "ema21": None, "vwap": None}
    if not token or len(token) < 15:
        return default_res
    try:
        headers = {
            "access-token": token,
            "client-id": client_id,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        now = datetime.now()
        from_date = (now - timedelta(days=3)).strftime("%Y-%m-%d 09:15:00")
        to_date = now.strftime("%Y-%m-%d 15:30:00")
        payload = {
            "securityId": str(cfg["sec_id"]),
            "exchangeSegment": cfg["seg"],
            "instrument": "INDEX",
            "interval": "5",
            "fromDate": from_date,
            "toDate": to_date,
        }
        r = requests.post("https://api.dhan.co/v2/charts/intraday", headers=headers, json=payload, timeout=6)
        if r.status_code != 200:
            return default_res
        data = r.json()
        closes = data.get("close", [])
        highs = data.get("high", [])
        lows = data.get("low", [])
        vols = data.get("volume", [])
        if not closes or len(closes) < 25:
            return default_res

        df = pd.DataFrame({
            "high": highs,
            "low": lows,
            "close": closes,
            "volume": vols if vols and len(vols) == len(closes) else [1.0] * len(closes),
        })
        df["ema9"] = df["close"].ewm(span=9, adjust=False).mean()
        df["ema21"] = df["close"].ewm(span=21, adjust=False).mean()
        tp = (df["high"] + df["low"] + df["close"]) / 3.0
        vol_sum = df["volume"].replace(0, 1.0).cumsum()
        df["vwap"] = (tp * df["volume"].replace(0, 1.0)).cumsum() / vol_sum

        last_c = float(df["close"].iloc[-1])
        ema9 = round(float(df["ema9"].iloc[-1]), 2)
        ema21 = round(float(df["ema21"].iloc[-1]), 2)
        vwap = round(float(df["vwap"].iloc[-1]), 2)

        if last_c > vwap and ema9 > ema21:
            trend = "UPTREND"
        elif last_c < vwap and ema9 < ema21:
            trend = "DOWNTREND"
        else:
            trend = "SIDEWAYS"

        return {"trend": trend, "ema9": ema9, "ema21": ema21, "vwap": vwap}
    except Exception:
        return default_res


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


def get_strike_for_mode(spot, step, strike_input, strike_mode, opt_type):
    if strike_input and int(strike_input) > 0:
        return int(strike_input)
    atm = round(spot / step) * step
    if strike_mode == "1-Step ITM":
        return atm - step if opt_type == "CE" else atm + step
    return atm


def fetch_dhan_auto_market(token, client_id, index_name, strike_input, strike_mode):
    cfg = INDEX_CONFIG[index_name]
    spot = cfg["default_spot"]
    step = cfg["step"]

    pcr = 1.05
    ce_strike = get_strike_for_mode(spot, step, strike_input, strike_mode, "CE")
    pe_strike = get_strike_for_mode(spot, step, strike_input, strike_mode, "PE")
    ce_ltp = cfg["base_ltp"]
    pe_ltp = round(cfg["base_ltp"] * 0.96, 2)
    ce_delta, pe_delta = 0.54, -0.52
    ce_theta, pe_theta = round(-cfg["base_ltp"] * 0.16, 1), round(-cfg["base_ltp"] * 0.15, 1)
    expiry = (datetime.now() + timedelta(days=(3 - datetime.now().weekday()) % 7)).strftime("%Y-%m-%d")
    source_mode = "DEMO FALLBACK"
    debug_msg = ""
    trend_info = {"trend": "UNKNOWN", "ema9": None, "ema21": None, "vwap": None}

    cid = (client_id or DEFAULT_CLIENT_ID).strip()
    active_token = (token or DEFAULT_DHAN_TOKEN).strip()

    if active_token and len(active_token) > 15:
        headers = {
            "access-token": active_token,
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
                ce_strike = get_strike_for_mode(spot, step, strike_input, strike_mode, "CE")
                pe_strike = get_strike_for_mode(spot, step, strike_input, strike_mode, "PE")

                oc_map = oc_data.get("oc", {})
                if oc_map:
                    total_ce_oi, total_pe_oi = 0, 0
                    for k, v in oc_map.items():
                        total_ce_oi += v.get("ce", {}).get("oi", 0)
                        total_pe_oi += v.get("pe", {}).get("oi", 0)
                    if total_ce_oi > 0:
                        pcr = round(total_pe_oi / total_ce_oi, 2)

                    ce_key = f"{ce_strike:.6f}"
                    pe_key = f"{pe_strike:.6f}"
                    ce_leg = oc_map.get(ce_key, {}).get("ce", {})
                    pe_leg = oc_map.get(pe_key, {}).get("pe", {})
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

            # Fetch 5-min EMA 9/21 + VWAP Trend
            trend_info = fetch_spot_trend_ema_vwap(active_token, cid, cfg)

        except Exception as e:
            debug_msg = f"Conn Err: {str(e)[:60]}"
    else:
        debug_msg = "Dhan Token रिकामा किंवा चुकीचा आहे"

    if source_mode != "DHAN LIVE":
        nse_spot = fetch_nse_fallback_spot(cfg["nse_sym"])
        if nse_spot:
            spot = nse_spot
            source_mode = "NSE LIVE SPOT"
        ce_strike = get_strike_for_mode(spot, step, strike_input, strike_mode, "CE")
        pe_strike = get_strike_for_mode(spot, step, strike_input, strike_mode, "PE")
        ce_diff = spot - ce_strike
        pe_diff = pe_strike - spot
        ce_ltp = round(max(0.0, ce_diff) + cfg["base_ltp"] * max(0.3, 1.0 - abs(ce_diff) / (step * 8)), 2)
        pe_ltp = round(max(0.0, pe_diff) + cfg["base_ltp"] * max(0.3, 1.0 - abs(pe_diff) / (step * 8)), 2)

    return {
        "spot": round(spot, 2),
        "ce_strike": ce_strike,
        "pe_strike": pe_strike,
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
        "debug": debug_msg,
        "trend": trend_info["trend"],
        "ema9": trend_info["ema9"],
        "ema21": trend_info["ema21"],
        "vwap": trend_info["vwap"],
    }


def generate_auto_trade(dhan_token, dhan_client_id, index_name, signal_mode, strike_mode, strike_price, lots, delta_guard, auto_refresh, sound_alert):
    active_token = (dhan_token or DEFAULT_DHAN_TOKEN).strip()
    if not active_token or len(active_token) < 15:
        return """
        <div style="background:#0f172a; border:1px solid #334155; border-radius:16px; padding:20px; text-align:center; color:#cbd5e1; max-width:440px; margin:12px auto;">
          🔐 कृपया वरच्या बॉक्समध्ये किंवा Render Environment मध्ये तुमचा <b>Dhan Daily Access Token</b> सेट करा आणि <b>SCAN LIVE MARKET</b> दाबा.
        </div>
        """

    lots = max(1, int(lots or 1))
    mkt = fetch_dhan_auto_market(active_token, dhan_client_id, index_name, strike_price, strike_mode)
    total_qty = lots * mkt["qty_per_lot"]
    now_str = datetime.now().strftime("%I:%M:%S %p")
    trend = mkt["trend"]

    if signal_mode == "MANUAL CE":
        chosen_type = "CE"
        chosen_strike = mkt["ce_strike"]
        ltp, delta, theta = mkt["ce_ltp"], mkt["ce_delta"], mkt["ce_theta"]
        action_badge = "BUY CE (MANUAL)"
        ai_summary = f"Manual CE मोड सक्रिय. {index_name} {chosen_strike} CE ({strike_mode}) | Trend: {trend} | PCR: {mkt['pcr']}."
    elif signal_mode == "MANUAL PE":
        chosen_type = "PE"
        chosen_strike = mkt["pe_strike"]
        ltp, delta, theta = mkt["pe_ltp"], mkt["pe_delta"], mkt["pe_theta"]
        action_badge = "BUY PE (MANUAL)"
        ai_summary = f"Manual PE मोड सक्रिय. {index_name} {chosen_strike} PE ({strike_mode}) | Trend: {trend} | PCR: {mkt['pcr']}."
    else:
        # NEW CONFLUENCE LOGIC: Spot Trend (EMA 9/21 + VWAP) + PCR
        if trend == "UPTREND" and mkt["pcr"] >= 0.95:
            chosen_type = "CE"
            chosen_strike = mkt["ce_strike"]
            ltp, delta, theta = mkt["ce_ltp"], mkt["ce_delta"], mkt["ce_theta"]
            action_badge = "BUY CE NOW"
            ai_summary = f"✅ Bullish Confluence! Spot ({mkt['spot']}) > VWAP ({mkt['vwap']}) | EMA9 ({mkt['ema9']}) > EMA21 ({mkt['ema21']}) | PCR: {mkt['pcr']}."
        elif trend == "DOWNTREND" and mkt["pcr"] <= 1.05:
            chosen_type = "PE"
            chosen_strike = mkt["pe_strike"]
            ltp, delta, theta = mkt["pe_ltp"], mkt["pe_delta"], mkt["pe_theta"]
            action_badge = "BUY PE NOW"
            ai_summary = f"✅ Bearish Confluence! Spot ({mkt['spot']}) < VWAP ({mkt['vwap']}) | EMA9 ({mkt['ema9']}) < EMA21 ({mkt['ema21']}) | PCR: {mkt['pcr']}."
        elif trend == "UNKNOWN":
            # Fallback if candle API unavailable: strict PCR only
            if mkt["pcr"] >= 1.15:
                chosen_type = "CE"
                chosen_strike = mkt["ce_strike"]
                ltp, delta, theta = mkt["ce_ltp"], mkt["ce_delta"], mkt["ce_theta"]
                action_badge = "BUY CE NOW"
                ai_summary = f"PCR ({mkt['pcr']}) Strong Bullish आहे. (EMA/VWAP डेटा उपलब्ध नाही)"
            elif mkt["pcr"] <= 0.75:
                chosen_type = "PE"
                chosen_strike = mkt["pe_strike"]
                ltp, delta, theta = mkt["pe_ltp"], mkt["pe_delta"], mkt["pe_theta"]
                action_badge = "BUY PE NOW"
                ai_summary = f"PCR ({mkt['pcr']}) Strong Bearish आहे. (EMA/VWAP डेटा उपलब्ध नाही)"
            else:
                chosen_type = "CE" if mkt["pcr"] >= 1.0 else "PE"
                chosen_strike = mkt["ce_strike"] if chosen_type == "CE" else mkt["pe_strike"]
                ltp = mkt["ce_ltp"] if chosen_type == "CE" else mkt["pe_ltp"]
                delta = mkt["ce_delta"] if chosen_type == "CE" else mkt["pe_delta"]
                theta = mkt["ce_theta"] if chosen_type == "CE" else mkt["pe_theta"]
                action_badge = "WAIT / NO TRADE"
                ai_summary = f"Trend अद्याप स्पष्ट नाही आणि PCR ({mkt['pcr']}) न्यूट्रल आहे."
        else:
            chosen_type = "CE" if trend == "UPTREND" else "PE"
            chosen_strike = mkt["ce_strike"] if chosen_type == "CE" else mkt["pe_strike"]
            ltp = mkt["ce_ltp"] if chosen_type == "CE" else mkt["pe_ltp"]
            delta = mkt["ce_delta"] if chosen_type == "CE" else mkt["pe_delta"]
            theta = mkt["ce_theta"] if chosen_type == "CE" else mkt["pe_theta"]
            action_badge = "WAIT / NO TRADE"
            ai_summary = f"⚠️ Trend ({trend}) आणि PCR ({mkt['pcr']}) मॅच होत नाहीत किंवा मार्केट Sideways आहे. फेक सिग्नल टाळण्यासाठी थांबा."

    entry_price = round(ltp)
    sl_price = round(entry_price * 0.91)
    t1_price = round(entry_price * 1.08)
    t2_price = round(entry_price * 1.16)

    if GEMINI_API_KEY and signal_mode == "AUTO (AI)":
        prompt = f"""
        You are NEHA TRADER PRO v4.1, an institutional Indian Index Options analyst.
        Decide BUY CE NOW, BUY PE NOW, or WAIT / NO TRADE based on BOTH Spot Trend (EMA 9/21 + VWAP) AND PCR.
        Never recommend BUY PE when Trend is UPTREND. Never recommend BUY CE when Trend is DOWNTREND.
        Return ONLY valid JSON:
        - Index: {index_name} | Spot: {mkt['spot']} | Trend: {trend} | EMA9: {mkt['ema9']} | EMA21: {mkt['ema21']} | VWAP: {mkt['vwap']} | PCR: {mkt['pcr']}
        - CE {mkt['ce_strike']} LTP: ₹{mkt['ce_ltp']} (Delta: {mkt['ce_delta']}, Theta: {mkt['ce_theta']})
        - PE {mkt['pe_strike']} LTP: ₹{mkt['pe_ltp']} (Delta: {mkt['pe_delta']}, Theta: {mkt['pe_theta']})

        JSON format:
        {{
          "option_type": "CE" or "PE",
          "action": "BUY CE NOW" or "BUY PE NOW" or "WAIT / NO TRADE",
          "entry": number,
          "sl": number,
          "t1": number,
          "t2": number,
          "analysis": "2 crisp lines in Marathi+English explaining EMA/VWAP Trend, PCR & decision."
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
            chosen_strike = mkt["ce_strike"] if chosen_type == "CE" else mkt["pe_strike"]
            action_badge = parsed.get("action", action_badge)
            entry_price = round(float(parsed.get("entry", entry_price)))
            sl_price = round(float(parsed.get("sl", sl_price)))
            t1_price = round(float(parsed.get("t1", t1_price)))
            t2_price = round(float(parsed.get("t2", t2_price)))
            ai_summary = parsed.get("analysis", ai_summary)
            delta = mkt["ce_delta"] if chosen_type == "CE" else mkt["pe_delta"]
            theta = mkt["ce_theta"] if chosen_type == "CE" else mkt["pe_theta"]
        except Exception:
            pass

    if delta_guard and abs(float(delta)) < 0.45 and "BUY" in action_badge.upper():
        action_badge = "WAIT (LOW DELTA < 0.45)"
        ai_summary = f"⚠️ Delta Guard Alert: सध्याचा Delta ({delta}) 0.45 पेक्षा कमी आहे. सुरक्षित एन्ट्रीसाठी 1-Step ITM निवडा किंवा थांबा."

    if "WAIT" in action_badge.upper() or "NO" in action_badge.upper():
        badge_bg = "linear-gradient(90deg, #ea580c, #f59e0b)"
        btn_text_color = "#ffffff"
    elif chosen_type == "PE":
        badge_bg = "linear-gradient(90deg, #e11d48, #fb7185)"
        btn_text_color = "#ffffff"
    else:
        badge_bg = "linear-gradient(90deg, #059669, #34d399)"
        btn_text_color = "#022c22"

    max_risk_rs = abs(entry_price - sl_price) * total_qty
    t1_profit_rs = abs(t1_price - entry_price) * total_qty
    t2_profit_rs = abs(t2_price - entry_price) * total_qty
    capital_req = entry_price * total_qty

    is_buy_signal = ("BUY" in action_badge.upper()) and ("WAIT" not in action_badge.upper())

    # Send Telegram Alert ONLY on valid BUY CE / BUY PE signal
    if is_buy_signal and signal_mode == "AUTO (AI)":
        tg_msg = (
            f"🚨 <b>NEHA TRADER PRO v4.1 — {action_badge}</b>\n"
            f"📌 <b>{index_name} {chosen_strike} {chosen_type}</b> ({strike_mode})\n"
            f"📈 Trend: <b>{trend}</b> | Spot: {mkt['spot']}\n"
            f"📊 PCR: {mkt['pcr']} | Delta: {delta}\n"
            f"🔵 Entry: ₹{entry_price}\n"
            f"🔴 SL: ₹{sl_price} (-₹{max_risk_rs:,})\n"
            f"🟢 T1: ₹{t1_price} (+₹{t1_profit_rs:,}) | T2: ₹{t2_price} (+₹{t2_profit_rs:,})"
        )
        send_telegram_alert(tg_msg)

    copy_text = (
        f"👑 NEHA TRADER PRO v4.1\\n"
        f"📌 {index_name} {chosen_strike} {chosen_type} ({strike_mode} | {signal_mode})\\n"
        f"⚡ Action: {action_badge} | Trend: {trend}\\n"
        f"🔵 Entry: ₹{entry_price}\\n"
        f"🔴 SL: ₹{sl_price} (Risk: -₹{max_risk_rs})\\n"
        f"🟢 T1: ₹{t1_price} (+₹{t1_profit_rs}) | T2: ₹{t2_price} (+₹{t2_profit_rs})\\n"
        f"📊 Spot: {mkt['spot']} | PCR: {mkt['pcr']} | Delta: {delta}"
    )

    bell_script = ""
    bell_banner = ""
    if sound_alert and is_buy_signal:
        bell_banner = '<div style="background:rgba(16,185,129,0.15); border:1px solid #10b981; color:#6ee7b7; font-size:11px; font-weight:800; padding:7px; border-radius:10px; text-align:center; margin-bottom:10px; letter-spacing:0.5px;">🔔 LIVE TRADE ALERT BELL TRIGGERED!</div>'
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

    refresh_script = ""
    if auto_refresh:
        refresh_script = """
        <script>
        setTimeout(function() {
            const btn = document.querySelector('.scan-btn');
            if (btn) { btn.click(); }
        }, 60000);
        </script>
        """

    opt_color = "#34d399" if chosen_type == "CE" else "#fb7185"
    trend_color = "#34d399" if trend == "UPTREND" else ("#fb7185" if trend == "DOWNTREND" else "#fbbf24")
    debug_html = f'<div style="font-size:11px; color:#fbbf24; margin-top:4px;">⚠️ {mkt["debug"]}</div>' if mkt["debug"] else ""
    auto_badge = "🔄 AUTO-SCAN ON (60s)" if auto_refresh else "⏸️ MANUAL MODE"

    html_dashboard = f"""
    {bell_script}
    {refresh_script}
    <div style="font-family: 'Segoe UI', Roboto, sans-serif; max-width: 440px; margin: 10px auto 0 auto; color: #f8fafc;">
      {bell_banner}
     
      <!-- LIVE TICKER STRIP -->
      <div style="background: linear-gradient(145deg, #0f172a, #0b1120); border: 1px solid #1e293b; border-radius: 16px; padding: 14px 16px; margin-bottom: 12px; box-shadow: 0 8px 20px rgba(0,0,0,0.4);">
        <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 8px;">
          <span style="background: linear-gradient(90deg, #0284c7, #38bdf8); color: #fff; font-weight: 800; font-size: 11px; padding: 4px 10px; border-radius: 20px; letter-spacing:0.5px;">
            ● LIVE {index_name}
          </span>
          <span style="font-size: 24px; font-weight: 900; color: #38bdf8;">{mkt['spot']}</span>
          <span style="font-size: 13px; color: #cbd5e1; background:#1e293b; padding:3px 9px; border-radius:8px;">PCR: <b style="color: #fff;">{mkt['pcr']}</b></span>
        </div>
        <div style="display:flex; justify-content:space-between; font-size: 12px; color: #94a3b8; margin-bottom: 6px;">
          <span>Trend: <b style="color:{trend_color};">{trend}</b></span>
          <span>VWAP: <b style="color:#f8fafc;">{mkt['vwap'] or '-'}</b></span>
          <span>EMA9/21: <b style="color:#f8fafc;">{mkt['ema9'] or '-'}/{mkt['ema21'] or '-'}</b></span>
        </div>
        <div style="display:flex; justify-content:space-between; font-size: 12px; color: #94a3b8; margin-bottom: 6px;">
          <span>CE {mkt['ce_strike']}: <b style="color:#34d399;">₹{mkt['ce_ltp']}</b></span>
          <span>PE {mkt['pe_strike']}: <b style="color:#fb7185;">₹{mkt['pe_ltp']}</b></span>
        </div>
        <div style="font-size: 12px; color: #94a3b8; margin-bottom: 6px;">
          Delta: <b style="color: #f8fafc;">{delta}</b> &nbsp;•&nbsp; Theta: <b style="color: #f87171;">{theta}</b>
        </div>
        <div style="display:flex; justify-content:space-between; align-items:center; font-size: 11px; color: #38bdf8; font-weight: 600;">
          <span>⏰ {now_str} • {mkt['mode']}</span>
          <span style="color: #10b981; font-weight: 800;">{auto_badge}</span>
        </div>
        {debug_html}
      </div>

      <!-- AUTO / MANUAL SELECTED STRIKE CARD -->
      <div style="background: linear-gradient(145deg, #111827, #0f172a); border: 1px solid #334155; border-radius: 18px; padding: 18px; margin-bottom: 12px; box-shadow: 0 8px 24px rgba(0,0,0,0.45);">
        <div style="display:flex; justify-content:space-between; align-items:center;">
          <span style="font-size: 11px; letter-spacing: 1px; color: #94a3b8; font-weight: 800;">{signal_mode} • {strike_mode}</span>
          <span style="font-size: 11px; color: #fbbf24; background:rgba(245,158,11,0.12); padding:3px 8px; border-radius:6px; font-weight: 700;">Cap: ₹{capital_req:,}</span>
        </div>
        <div style="font-size: 28px; font-weight: 900; color: #ffffff; margin: 8px 0 4px 0;">
          {index_name} {chosen_strike} <span style="color: {opt_color};">{chosen_type}</span>
        </div>
        <div style="font-size: 13px; color: #9ca3af; margin-bottom: 14px;">
          Qty: <b style="color: #e5e7eb;">{total_qty}</b> ({lots} Lot) &nbsp;|&nbsp; Max Risk: <b style="color:#f87171;">-₹{max_risk_rs:,}</b>
        </div>
        <div style="background: {badge_bg}; color: {btn_text_color}; font-weight: 900; text-align: center; padding: 12px; border-radius: 12px; font-size: 16px; letter-spacing:0.5px;">
          {action_badge}
        </div>
      </div>

      <!-- COMPACT 2x2 LEVELS GRID -->
      <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-bottom: 12px;">
        <div style="background: linear-gradient(180deg, #0c2d57 0%, #091d36 100%); border-top: 3px solid #38bdf8; border-radius: 14px; padding: 14px; text-align: center;">
          <div style="font-size: 10px; font-weight: 800; letter-spacing: 1.5px; color: #7dd3fc;">ENTRY</div>
          <div style="font-size: 28px; font-weight: 900; color: #ffffff; margin-top: 2px;">₹{entry_price}</div>
        </div>
        <div style="background: linear-gradient(180deg, #451015 0%, #290a0d 100%); border-top: 3px solid #ef4444; border-radius: 14px; padding: 14px; text-align: center;">
          <div style="font-size: 10px; font-weight: 800; letter-spacing: 1.5px; color: #fca5a5;">SL (-₹{max_risk_rs:,})</div>
          <div style="font-size: 28px; font-weight: 900; color: #ffffff; margin-top: 2px;">₹{sl_price}</div>
        </div>
        <div style="background: linear-gradient(180deg, #063b22 0%, #042415 100%); border-top: 3px solid #10b981; border-radius: 14px; padding: 14px; text-align: center;">
          <div style="font-size: 10px; font-weight: 800; letter-spacing: 1.5px; color: #6ee7b7;">T1 (+₹{t1_profit_rs:,})</div>
          <div style="font-size: 28px; font-weight: 900; color: #ffffff; margin-top: 2px;">₹{t1_price}</div>
        </div>
        <div style="background: linear-gradient(180deg, #063b22 0%, #042415 100%); border-top: 3px solid #10b981; border-radius: 14px; padding: 14px; text-align: center;">
          <div style="font-size: 10px; font-weight: 800; letter-spacing: 1.5px; color: #6ee7b7;">T2 (+₹{t2_profit_rs:,})</div>
          <div style="font-size: 28px; font-weight: 900; color: #ffffff; margin-top: 2px;">₹{t2_price}</div>
        </div>
      </div>

      <!-- 1-CLICK COPY SIGNAL BUTTON -->
      <button onclick="navigator.clipboard.writeText('{copy_text}'); this.innerText='✅ SIGNAL COPIED TO CLIPBOARD!'; setTimeout(()=>this.innerText='📋 COPY TRADE SIGNAL', 2500);"
              style="width:100%; background:#1e293b; border:1px solid #475569; color:#f8fafc; font-weight:800; font-size:13px; padding:12px; border-radius:12px; cursor:pointer; margin-bottom:12px;">
        📋 COPY TRADE SIGNAL
      </button>

      <!-- ANALYSIS -->
      <div style="background: #0f172a; border: 1px solid #1e293b; border-radius: 14px; padding: 14px 16px;">
        <div style="font-size: 12px; font-weight: 800; color: #c084fc; margin-bottom: 5px;">
          🧠 NEHA TRADER PRO v4.1 ANALYSIS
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
    background: radial-gradient(circle at top, #0f172a 0%, #020617 100%) !important;
    color: #f8fafc !important;
    max-width: 460px !important;
    margin: 0 auto !important;
    padding: 10px !important;
}
.gradio-container .panel, .gradio-container .block, .gradio-container .form {
    background: #0f172a !important;
    border: 1px solid #1e293b !important;
    border-radius: 14px !important;
    color: #f8fafc !important;
}
.gradio-container label span {
    color: #94a3b8 !important;
    font-weight: 700 !important;
    font-size: 12px !important;
}
.gradio-container input, .gradio-container select, .gradio-container textarea {
    background: #1e293b !important;
    border: 1px solid #334155 !important;
    color: #f8fafc !important;
    border-radius: 10px !important;
}
.pro-header {
    background: linear-gradient(135deg, #111827 0%, #1e293b 100%);
    border: 1.5px solid #f59e0b;
    border-radius: 18px;
    padding: 18px 14px;
    text-align: center;
    margin-bottom: 12px;
    box-shadow: 0 6px 24px rgba(245, 158, 11, 0.15);
}
.pro-header h1 {
    color: #fbbf24 !important;
    font-size: 24px !important;
    font-weight: 900 !important;
    margin: 0 0 4px 0 !important;
}
.pro-header p {
    color: #94a3b8 !important;
    font-size: 11px !important;
    margin: 0 !important;
    letter-spacing: 0.4px;
}
.scan-btn {
    background: linear-gradient(90deg, #ea580c, #f97316, #fbbf24) !important;
    color: #020617 !important;
    font-weight: 900 !important;
    font-size: 15px !important;
    border-radius: 14px !important;
    border: none !important;
    padding: 14px !important;
    box-shadow: 0 6px 20px rgba(249, 115, 22, 0.35) !important;
    margin-top: 6px !important;
}
/* Radio Buttons (AUTO / MANUAL CE / MANUAL PE) Clear Highlight */
.gradio-container label.selected {
    background: linear-gradient(90deg, #0284c7, #0ea5e9) !important;
    border: 2px solid #38bdf8 !important;
    color: #ffffff !important;
    box-shadow: 0 0 12px rgba(56, 189, 248, 0.5) !important;
}
.gradio-container label:has(input[value="MANUAL CE"]:checked) {
    background: linear-gradient(90deg, #059669, #10b981) !important;
    border: 2px solid #34d399 !important;
    color: #ffffff !important;
    box-shadow: 0 0 12px rgba(16, 185, 129, 0.5) !important;
}
.gradio-container label:has(input[value="MANUAL PE"]:checked) {
    background: linear-gradient(90deg, #e11d48, #f43f5e) !important;
    border: 2px solid #fb7185 !important;
    color: #ffffff !important;
    box-shadow: 0 0 12px rgba(244, 63, 94, 0.5) !important;
}
.gradio-container input[type="radio"]:checked {
    accent-color: #ffffff !important;
    border: 2px solid #ffffff !important;
    background-color: #ffffff !important;
}
/* Checkboxes (Delta Guard / Auto / Bell) Clear Highlight */
.gradio-container input[type="checkbox"]:checked {
    accent-color: #f97316 !important;
    background-color: #f97316 !important;
    border-color: #fb923c !important;
}
.gradio-container label span {
    color: inherit !important;
}
"""

with gr.Blocks(css=custom_css, title="NEHA TRADER PRO v4.1") as app:
    gr.HTML(
        """
        <div class="pro-header">
            <h1>👑 NEHA TRADER PRO v4.1</h1>
            <p>EMA/VWAP Trend + PCR • Telegram Alerts • Auto Token (24h)</p>
        </div>
        """
    )

    with gr.Group():
        with gr.Row():
            dhan_token = gr.Textbox(
                value=DEFAULT_DHAN_TOKEN,
                label="🔐 Dhan Daily Token",
                type="password",
                placeholder="Auto-loaded from Render"
            )
            dhan_client_id = gr.Textbox(
                value=DEFAULT_CLIENT_ID,
                label="🆔 Client ID"
            )

        with gr.Row():
            signal_mode = gr.Radio(
                ["AUTO (AI)", "MANUAL CE", "MANUAL PE"],
                value="AUTO (AI)",
                label="⚡ Signal Mode (Auto kiwa Manual CE/PE)"
            )

        with gr.Row():
            index_name = gr.Dropdown(
                ["NIFTY", "BANKNIFTY", "SENSEX"],
                value="NIFTY",
                label="📈 Index"
            )
            strike_mode = gr.Dropdown(
                ["1-Step ITM", "ATM"],
                value="1-Step ITM",
                label="🎯 Strike Mode"
            )

        with gr.Row():
            strike_price = gr.Number(
                value=0,
                label="🔢 Custom Strike (0=Auto)"
            )
            lots = gr.Number(
                value=1,
                minimum=1,
                step=1,
                label="📦 Lots"
            )

        with gr.Row():
            delta_guard = gr.Checkbox(value=True, label="🛡️ Delta Guard")
            auto_refresh = gr.Checkbox(value=True, label="🔄 Auto (60s)")
            sound_alert = gr.Checkbox(value=True, label="🔔 Bell")

    scan_btn = gr.Button("🚀 SCAN LIVE MARKET (v4.1)", elem_classes="scan-btn")
    output_ui = gr.HTML()

    scan_btn.click(
        fn=generate_auto_trade,
        inputs=[dhan_token, dhan_client_id, index_name, signal_mode, strike_mode, strike_price, lots, delta_guard, auto_refresh, sound_alert],
        outputs=output_ui
    )

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 7860))
    app.launch(server_name="0.0.0.0", server_port=port)
