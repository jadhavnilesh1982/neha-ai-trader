import os
import json
import time
from datetime import datetime
import pandas as pd
import requests
import gradio as gr
from google import genai
from google.genai import types

# Render.com च्या Environment Variables मधून सुरक्षितपणे API Key घेणे
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()

def analyze_trade_setup(
    index_name,
    spot_price,
    ema_9,
    ema_21,
    ema_50,
    vwap_status,
    rsi_val,
    adx_val,
    volume_spike,
    smc_structure,
    option_ltp,
    bid_ask_spread,
    daily_loss_used,
    max_daily_loss,
    chart_notes
):
    if not GEMINI_API_KEY:
        return "⚠️ ERROR: Render Environment Variables मध्ये 'GEMINI_API_KEY' सापडली नाही. कृपया ती सेट करा."

    # Risk & Kill-Switch Guardrail
    if daily_loss_used >= max_daily_loss:
        return (
            "🛑 **NO TRADE — DAILY LOSS KILL-SWITCH TRIGGERED**\n\n"
            f"तुमची आजची कमाल तोटा मर्यादा (₹{max_daily_loss:,.0f}) पूर्ण झाली आहे. "
            "आजचे ट्रेडिंग थांबवा आणि भांडवल सुरक्षित ठेवा."
        )

    if bid_ask_spread > 5.0:
        return (
            "⚠️ **NO TRADE — HIGH BID-ASK SPREAD**\n\n"
            f"सध्याचा स्प्रेड (₹{bid_ask_spread:.2f}) खूप जास्त आहे. स्लिपेज टाळण्यासाठी एन्ट्री घेऊ नका."
        )

    # Strike Selection Logic (ATM, 1 ITM, 1 OTM)
    step = 50 if index_name == "NIFTY" else 100
    atm_strike = round(spot_price / step) * step
    itm_ce = atm_strike - step
    otm_ce = atm_strike + step
    itm_pe = atm_strike + step
    otm_pe = atm_strike - step

    prompt = f"""
    You are NEHA AI TRADER PRO, an expert Indian Index Options Scalping & Price Action Analyst (NIFTY, BANKNIFTY, SENSEX).
    Analyze the current 5-minute market setup strictly for BUY CE, BUY PE, or NO TRADE.
    Never suggest option selling. Prioritize capital protection, momentum confirmation, and strict Stop-Loss.

    Market Snapshot ({datetime.now().strftime('%H:%M IST')}):
    - Index: {index_name} | Spot Price: {spot_price}
    - Calculated Strikes -> ATM: {atm_strike} | CE (ITM: {itm_ce}, OTM: {otm_ce}) | PE (ITM: {itm_pe}, OTM: {otm_pe})
    - EMAs: 9 EMA = {ema_9}, 21 EMA = {ema_21}, 50 EMA = {ema_50}
    - VWAP Position: {vwap_status}
    - RSI (14): {rsi_val} | ADX (14): {adx_val}
    - Volume Breakout/Spike: {volume_spike}
    - Smart Money Concepts (SMC) / Structure: {smc_structure}
    - Selected Option LTP: ₹{option_ltp} | Bid-Ask Spread: ₹{bid_ask_spread}
    - Risk Status: Used Loss ₹{daily_loss_used} / Max Cap ₹{max_daily_loss}
    - Trader Notes: {chart_notes}

    Provide a sharp, actionable Marathi + English trading verdict in this exact format:
    1. **SIGNAL:** [BUY CE / BUY PE / NO TRADE] (Confidence: X%)
    2. **RECOMMENDED STRIKE:** [Exact Strike CE/PE - ATM or 1-step ITM]
    3. **ENTRY ZONE:** ₹XX - ₹XX
    4. **STRICT STOP-LOSS (SL):** ₹XX (Max risk per lot)
    5. **TARGETS:** T1: ₹XX | T2: ₹XX (Trail SL after T1)
    6. **PRICE ACTION & SMC REASONING:** (2-3 crisp bullet points explaining EMA alignment, VWAP, RSI/ADX strength, and trap avoidance)
    """

    try:
        client = genai.Client(api_key=GEMINI_API_KEY)
        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
            config=types.GenerateContentConfig(
                temperature=0.2,
            )
        )
        return response.text
    except Exception as e:
        return f"❌ AI Analysis Error: {str(e)}"


with gr.Blocks(theme=gr.themes.Soft(primary_hue="emerald", neutral_hue="slate"), title="NEHA AI TRADER PRO") as app:
    gr.Markdown(
        """
        # 📈 NEHA AI TRADER PRO — Index Options Scalping Engine
        **NIFTY • BANKNIFTY • SENSEX | Price Action + EMA/VWAP/RSI/ADX + SMC Guardrails**
        """
    )

    with gr.Row():
        with gr.Column(scale=1):
            gr.Markdown("### 1️⃣ Market & Indicator Inputs (5-Min TF)")
            index_name = gr.Dropdown(["NIFTY", "BANKNIFTY", "SENSEX"], value="NIFTY", label="Index")
            spot_price = gr.Number(value=24000, label="Current Spot Price")
            with gr.Row():
                ema_9 = gr.Number(value=24010, label="9 EMA")
                ema_21 = gr.Number(value=23980, label="21 EMA")
                ema_50 = gr.Number(value=23920, label="50 EMA")
            vwap_status = gr.Dropdown(
                ["Above VWAP (Bullish)", "Below VWAP (Bearish)", "Sideways / At VWAP (Choppy)"],
                value="Above VWAP (Bullish)",
                label="VWAP Position"
            )
            with gr.Row():
                rsi_val = gr.Slider(0, 100, value=62, label="RSI (14)")
                adx_val = gr.Slider(0, 60, value=26, label="ADX (14)")
            volume_spike = gr.Radio(["Strong Breakout Volume", "Normal Volume", "Low / Dry Volume"], value="Strong Breakout Volume", label="Volume Filter")
            smc_structure = gr.Dropdown(
                [
                    "Bullish BOS + Order Block Retest",
                    "Bearish BOS + Supply Retest",
                    "Liquidity Sweep (Bullish Reversal)",
                    "Liquidity Sweep (Bearish Reversal)",
                    "Range-Bound / No Clear Structure"
                ],
                value="Bullish BOS + Order Block Retest",
                label="SMC / Price Action Structure"
            )

        with gr.Column(scale=1):
            gr.Markdown("### 2️⃣ Option Premium & Risk Shield")
            with gr.Row():
                option_ltp = gr.Number(value=145.0, label="Option LTP (₹)")
                bid_ask_spread = gr.Number(value=0.8, label="Bid-Ask Spread (₹)")
            with gr.Row():
                daily_loss_used = gr.Number(value=0, label="Today's Realized Loss (₹)")
                max_daily_loss = gr.Number(value=5000, label="Daily Kill-Switch Limit (₹)")
            chart_notes = gr.Textbox(
                lines=3,
                placeholder="उदा. Day High ब्रेकआऊट झाला आहे, BankNifty पण सपोर्ट करत आहे...",
                label="Additional Price Action Notes"
            )
            analyze_btn = gr.Button("🚀 ANALYZE 5-MIN SETUP", variant="primary", size="lg")

            gr.Markdown("### 3️⃣ AI Trade Execution Verdict")
            output_box = gr.Markdown("सेटअप तपासून **ANALYZE 5-MIN SETUP** बटण दाबा...")

    analyze_btn.click(
        fn=analyze_trade_setup,
        inputs=[
            index_name, spot_price, ema_9, ema_21, ema_50,
            vwap_status, rsi_val, adx_val, volume_spike, smc_structure,
            option_ltp, bid_ask_spread, daily_loss_used, max_daily_loss, chart_notes
        ],
        outputs=output_box
    )

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 7860))
    app.launch(server_name="0.0.0.0", server_port=port)
