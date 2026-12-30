"""محلل الذهب XAU/USD: فرص السوينغ القوية فقط (ساعة + اتجاه 4 ساعات)."""
import json
import os
import sys

import pandas as pd
import requests

# الاسم، الفريم، دقائق الشمعة، وقف الخسارة والهدف بمضاعفات ATR
MODES = [("سوينغ قوي 🌊", "1h", 60, 1.5, 4.5)]
ADX_MIN = 22  # أقل قوة اتجاه
STATE = "state.json"


def env(name):
    value = os.getenv(name)
    if not value:
        sys.exit(f"ناقص متغير البيئة: {name}")
    return value


def fetch(interval, minutes, size=5000):
    r = requests.get(
        "https://api.twelvedata.com/time_series",
        params={"symbol": "XAU/USD", "interval": interval, "outputsize": size,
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
    return df[df["datetime"] + pd.Timedelta(minutes=minutes) <= now].reset_index(drop=True)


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

    # قوة الاتجاه ADX
    up_move, down_move = df["high"].diff(), -df["low"].diff()
    plus = up_move.where((up_move > down_move) & (up_move > 0), 0.0)
    minus = down_move.where((down_move > up_move) & (down_move > 0), 0.0)
    pdi, mdi = wilder(plus) / df["atr"], wilder(minus) / df["atr"]
    total = (pdi + mdi).replace(0, float("nan"))
    df["adx"] = wilder((100 * (pdi - mdi).abs() / total).fillna(0))

    # اتجاه 4 ساعات من الشموع المغلقة فقط (لفريم الساعة)
    h4 = df.set_index("datetime")["close"].resample("4h").last().dropna()
    trend = (h4 > ema(h4, 200)).map({True: 1, False: -1})
    trend.index = trend.index + pd.Timedelta(hours=4)  # وقت إغلاق الشمعة
    closes = df["datetime"] + pd.Timedelta(hours=1)
    df["h4"] = trend.reindex(closes, method="ffill").to_numpy()
    return df


def signal(df, i, sl_atr, tp_atr):
    """شراء: اتجاه صاعد + تقاطع MACD لفوق + RSI مناسب. البيع عكسه."""
    row, prev = df.iloc[i], df.iloc[i - 1]
    if not row.adx >= ADX_MIN:
        return None
    up = row.close > row.ema200 and row.ema50 > row.ema200 and row.h4 == 1
    down = row.close < row.ema200 and row.ema50 < row.ema200 and row.h4 == -1
    if up and 45 < row.rsi < 70 and prev["hist"] <= 0 < row["hist"]:
        side, d = "BUY", 1
    elif down and 30 < row.rsi < 55 and prev["hist"] >= 0 > row["hist"]:
        side, d = "SELL", -1
    else:
        return None
    return {"side": side, "dir": d, "price": row.close, "rsi": row.rsi,
            "sl": row.close - d * sl_atr * row.atr,
            "tp": row.close + d * tp_atr * row.atr, "adx": row.adx, "time": row.datetime}


def send(text):
    r = requests.post(f"https://api.telegram.org/bot{env('TG_TOKEN')}/sendMessage",
                      data={"chat_id": env("TG_CHAT_ID"), "text": text}, timeout=20)
    r.raise_for_status()


def message(s, name, interval):
    title = "🟢 إشارة شراء" if s["side"] == "BUY" else "🔴 إشارة بيع"
    return (f"{title} — {name} — الذهب ({interval})\n"
            f"السعر: {s['price']:.2f}\n"
            f"وقف الخسارة: {s['sl']:.2f}\n"
            f"الهدف: {s['tp']:.2f}\n"
            f"RSI: {s['rsi']:.0f} | قوة الاتجاه: {s['adx']:.0f}\n"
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


def report(spread=0.3):
    """تجربة على آخر 5000 شمعة، مع خصم سبريد تقريبي."""
    lines = ["📒 تقرير على الماضي"]
    for name, interval, minutes, sl_atr, tp_atr in MODES:
        df = indicators(fetch(interval, minutes, 5000))
        results, i = [], 800
        while i < len(df):
            s = signal(df, i, sl_atr, tp_atr)
            if s:
                d, risk = s["dir"], abs(s["price"] - s["sl"])
                for j in range(i + 1, len(df)):
                    bar = df.iloc[j]
                    # لو انضرب الوقف والهدف بنفس الشمعة نحسبها خسارة
                    if (bar.low <= s["sl"]) if d == 1 else (bar.high >= s["sl"]):
                        r = -1.0
                    elif (bar.high >= s["tp"]) if d == 1 else (bar.low <= s["tp"]):
                        r = tp_atr / sl_atr
                    else:
                        continue
                    results.append(r - spread / risk)
                    i = j
                    break
            i += 1
        lines.append(f"\n{name} (من {df.iloc[800].datetime:%Y-%m-%d})")
        if results:
            wins = sum(x > 0 for x in results)
            lines.append(f"الصفقات: {len(results)}\nالرابحة: {wins / len(results):.0%}\n"
                         f"الصافي: {sum(results):+.1f}R")
        else:
            lines.append("ما في صفقات مغلقة")
    lines.append("\nR = مقدار المخاطرة بالصفقة. الماضي ما بيضمن المستقبل.")
    send("\n".join(lines))


def once():
    """فحص السكالب والسوينغ، بدون تكرار نفس الإشارة."""
    try:
        with open(STATE) as f:
            sent = json.load(f)
    except (OSError, ValueError):
        sent = {}
    for name, interval, minutes, sl, tp in MODES:
        df = indicators(fetch(interval, minutes))
        s = signal(df, len(df) - 1, sl, tp)
        candle = df.iloc[-1].datetime
        fresh = pd.Timestamp.now(tz="UTC") - candle < pd.Timedelta(minutes=minutes + 20)
        if s and fresh and sent.get(interval) != str(candle):
            send(message(s, name, interval))
            sent[interval] = str(candle)
        print(f"{interval} | {df.iloc[-1].close:.2f} | {s['side'] if s else 'لا إشارة'}")
    with open(STATE, "w") as f:
        json.dump(sent, f)
    try:
        reply_commands(df)   # /price على فريم الساعة
    except requests.RequestException as e:
        print("خطأ بقراءة الأوامر:", type(e).__name__)


if __name__ == "__main__":
    if "--test" in sys.argv:
        send("✅ محلل الذهب اشتغل (سوينغ قوي)")
        report()
    once()
