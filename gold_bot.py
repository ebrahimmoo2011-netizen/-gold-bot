"""محلل الذهب XAU/USD بتنبيهات تلغرام.

التثبيت:   pip install requests pandas
المتغيرات: TD_API_KEY , TG_TOKEN , TG_CHAT_ID
التشغيل:   python gold_bot.py              (مراقبة مستمرة)
           python gold_bot.py --backtest   (تجربة على الماضي)
"""
import os
import sys
import time

import pandas as pd
import requests

INTERVAL, MINUTES = "15min", 15
SL_ATR, TP_ATR = 1.5, 3.0   # وقف الخسارة والهدف بمضاعفات ATR


def env(name):
    value = os.getenv(name)
    if not value:
        sys.exit(f"ناقص متغير البيئة: {name}")
    return value


def fetch(size=500):
    r = requests.get(
        "https://api.twelvedata.com/time_series",
        params={"symbol": "XAU/USD", "interval": INTERVAL, "outputsize": size,
                "timezone": "UTC", "apikey": env("TD_API_KEY")},
        timeout=20,
    )
    data = r.json()
    if "values" not in data:
        raise RuntimeError(data.get("message", "رد غير متوقع"))
    df = pd.DataFrame(data["values"])
    df["datetime"] = pd.to_datetime(df["datetime"], utc=True)
    df = df.sort_values("datetime").reset_index(drop=True)
    df[["open", "high", "low", "close"]] = df[["open", "high", "low", "close"]].astype(float)
    # نحلل الشموع المغلقة فقط
    now = pd.Timestamp.now(tz="UTC")
    return df[df["datetime"] + pd.Timedelta(minutes=MINUTES) <= now].reset_index(drop=True)


def indicators(df):
    c = df["close"]
    ema = lambda s, n: s.ewm(span=n, adjust=False).mean()
    wilder = lambda s: s.ewm(alpha=1 / 14, adjust=False).mean()

    df["ema50"], df["ema200"] = ema(c, 50), ema(c, 200)
    macd = ema(c, 12) - ema(c, 26)
    df["hist"] = macd - ema(macd, 9)

    diff = c.diff()
    df["rsi"] = 100 - 100 / (1 + wilder(diff.clip(lower=0)) / wilder(-diff.clip(upper=0)))

    prev = c.shift()
    tr = pd.concat([df["high"] - df["low"], (df["high"] - prev).abs(),
                    (df["low"] - prev).abs()], axis=1).max(axis=1)
    df["atr"] = wilder(tr)
    return df


def signal(df, i):
    """شراء: اتجاه صاعد + تقاطع MACD لفوق + RSI مناسب. البيع عكسه."""
    row, prev = df.iloc[i], df.iloc[i - 1]
    up = row.close > row.ema200 and row.ema50 > row.ema200
    down = row.close < row.ema200 and row.ema50 < row.ema200
    if up and prev["hist"] <= 0 < row["hist"] and 45 < row.rsi < 70:
        side, d = "BUY", 1
    elif down and prev["hist"] >= 0 > row["hist"] and 30 < row.rsi < 55:
        side, d = "SELL", -1
    else:
        return None
    return {"side": side, "dir": d, "price": row.close, "rsi": row.rsi,
            "sl": row.close - d * SL_ATR * row.atr,
            "tp": row.close + d * TP_ATR * row.atr, "time": row.datetime}


def send(text):
    r = requests.post(f"https://api.telegram.org/bot{env('TG_TOKEN')}/sendMessage",
                      data={"chat_id": env("TG_CHAT_ID"), "text": text}, timeout=20)
    r.raise_for_status()


def message(s):
    title = "🟢 إشارة شراء" if s["side"] == "BUY" else "🔴 إشارة بيع"
    return (f"{title} — الذهب ({INTERVAL})\n"
            f"السعر: {s['price']:.2f}\n"
            f"وقف الخسارة: {s['sl']:.2f}\n"
            f"الهدف: {s['tp']:.2f}\n"
            f"RSI: {s['rsi']:.0f}\n"
            f"الشمعة: {s['time']:%Y-%m-%d %H:%M} UTC")


def reply_commands(df):
    """يرد على /price إذا انبعت من صاحب البوت فقط."""
    url = f"https://api.telegram.org/bot{env('TG_TOKEN')}/getUpdates"
    updates = requests.get(url, timeout=20).json().get("result", [])
    if not updates:
        return
    # نعلّم الرسائل إنها انقرأت عشان ما نرد مرتين
    requests.get(url, params={"offset": updates[-1]["update_id"] + 1}, timeout=20)
    asked = any(
        str(u.get("message", {}).get("chat", {}).get("id")) == env("TG_CHAT_ID").strip()
        and u["message"].get("text", "").strip().lower().startswith("/price")
        for u in updates)
    if not asked:
        return
    row = df.iloc[-1]
    if row.close > row.ema200 and row.ema50 > row.ema200:
        trend = "صاعد ⬆️"
    elif row.close < row.ema200 and row.ema50 < row.ema200:
        trend = "هابط ⬇️"
    else:
        trend = "مش واضح ↔️"
    send(f"💰 الذهب: {row.close:.2f}\nالاتجاه: {trend}\nRSI: {row.rsi:.0f}\n"
         f"الشمعة: {row.datetime:%Y-%m-%d %H:%M} UTC")


def backtest():
    df = indicators(fetch(5000))
    results, i = [], 200
    while i < len(df):
        s = signal(df, i)
        if s:
            for j in range(i + 1, len(df)):
                bar, d = df.iloc[j], s["dir"]
                # لو انضرب الاثنين بنفس الشمعة نحسبها خسارة
                if (bar.low <= s["sl"]) if d == 1 else (bar.high >= s["sl"]):
                    results.append(-1.0)
                elif (bar.high >= s["tp"]) if d == 1 else (bar.low <= s["tp"]):
                    results.append(TP_ATR / SL_ATR)
                else:
                    continue
                i = j
                break
        i += 1
    if not results:
        print("ما في صفقات مغلقة.")
        return
    wins = sum(x > 0 for x in results)
    print(f"الصفقات: {len(results)} | الرابحة: {wins / len(results):.0%} | "
          f"الصافي: {sum(results):+.1f}R (بدون سبريد وعمولة)")


def once():
    """فحص واحد لآخر شمعة مغلقة (للتشغيل المجدول)."""
    df = indicators(fetch())
    s = signal(df, len(df) - 1)
    age = pd.Timestamp.now(tz="UTC") - df.iloc[-1].datetime
    if s and age < pd.Timedelta(minutes=3 * MINUTES):
        send(message(s))
    print(f"{df.iloc[-1].close:.2f} | {s['side'] if s else 'لا إشارة'}")
    try:
        reply_commands(df)
    except requests.RequestException as e:
        print("خطأ بقراءة الأوامر:", type(e).__name__)


def run():
    send("✅ محلل الذهب اشتغل")
    last = None
    while True:
        try:
            df = indicators(fetch())
            candle = df.iloc[-1].datetime
            if candle != last:
                age = pd.Timestamp.now(tz="UTC") - candle
                s = signal(df, len(df) - 1)
                # نتجاهل الشموع القديمة (مثلاً وقت إغلاق السوق)
                if s and age < pd.Timedelta(minutes=2 * MINUTES):
                    send(message(s))
                last = candle
                print(f"{candle:%H:%M} UTC | {df.iloc[-1].close:.2f} | "
                      f"{s['side'] if s else 'لا إشارة'}")
        except Exception as e:
            # ما نطبع الرابط لأنه فيه المفاتيح
            print("خطأ:", type(e).__name__ if isinstance(e, requests.RequestException) else e)
        time.sleep(180)   # حوالي 480 طلب باليوم، ضمن الحد المجاني


if __name__ == "__main__":
    if "--test" in sys.argv:
        send("✅ محلل الذهب اشتغل")
        once()
    elif "--once" in sys.argv:
        once()
    elif "--backtest" in sys.argv:
        backtest()
    else:
        run()
