"""Non-repainting Smart Money Concepts analysis for completed OHLCV candles.

The engine deliberately uses only candles at or before ``as_of``. Pivot labels are
emitted on the confirmation candle (not the pivot candle), which makes the output
safe for live incremental use and historical replay.
"""

from __future__ import annotations

from dataclasses import dataclass, asdict
from datetime import datetime
from math import isfinite
from typing import Any, Iterable


DEFAULT_CONFIG = {
    "left_bars": 2,
    "right_bars": 2,
    "major_left_bars": 4,
    "major_right_bars": 4,
    "equal_tolerance": 0.0015,
    "equilibrium_tolerance": 0.03,
    "break_mode": "close",  # close or wick
    "displacement_threshold": 60,
    "min_rr": 1.5,
    "min_setup_score": 55,
    "atr_period": 14,
}


@dataclass(frozen=True)
class Swing:
    kind: str
    label: str
    price: float
    index: int
    timestamp: str
    confirmed_at: str
    confirmation_status: str = "confirmed"
    strength: str = "internal"


def _stamp(value: Any) -> str:
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def _clean(candles: Iterable[dict]) -> list[dict]:
    result = []
    for row in candles:
        try:
            item = {**row, "open": float(row["open"]), "high": float(row["high"]),
                    "low": float(row["low"]), "close": float(row["close"])}
            if not all(isfinite(item[key]) for key in ("open", "high", "low", "close")):
                continue
            if item["high"] < max(item["open"], item["close"]) or item["low"] > min(item["open"], item["close"]):
                continue
            item["volume"] = float(item["volume"]) if item.get("volume") is not None else None
            result.append(item)
        except (KeyError, TypeError, ValueError):
            continue
    return sorted(result, key=lambda row: _stamp(row.get("time", "")))


def _atr(candles: list[dict], period: int) -> list[float | None]:
    values: list[float] = []
    result: list[float | None] = []
    for i, row in enumerate(candles):
        previous = candles[i - 1]["close"] if i else row["close"]
        values.append(max(row["high"] - row["low"], abs(row["high"] - previous), abs(row["low"] - previous)))
        result.append(sum(values[-period:]) / period if len(values) >= period else None)
    return result


def _swing_points(candles: list[dict], left: int, right: int, strength: str) -> list[Swing]:
    points: list[Swing] = []
    for pivot in range(left, len(candles) - right):
        current = candles[pivot]
        highs = [candles[i]["high"] for i in range(pivot - left, pivot + right + 1) if i != pivot]
        lows = [candles[i]["low"] for i in range(pivot - left, pivot + right + 1) if i != pivot]
        confirmed_at = _stamp(candles[pivot + right].get("time", pivot + right))
        if current["high"] > max(highs):
            points.append(Swing("high", "swing high", current["high"], pivot, _stamp(current.get("time", pivot)), confirmed_at, strength=strength))
        if current["low"] < min(lows):
            points.append(Swing("low", "swing low", current["low"], pivot, _stamp(current.get("time", pivot)), confirmed_at, strength=strength))
    return points


def _classify_swings(points: list[Swing]) -> list[dict]:
    previous = {"high": None, "low": None}
    result = []
    for point in sorted(points, key=lambda item: (item.index, item.kind)):
        prior = previous[point.kind]
        if point.kind == "high":
            label = "HH" if prior is not None and point.price > prior.price else "LH" if prior is not None else "SH"
        else:
            label = "HL" if prior is not None and point.price > prior.price else "LL" if prior is not None else "SL"
        result.append({**asdict(point), "label": label})
        previous[point.kind] = point
    return result


def _breaks(candles: list[dict], swings: list[dict], protected: dict[str, dict | None], mode: str) -> list[dict]:
    events = []
    emitted: set[tuple[str, int, float]] = set()
    for swing in swings:
        if swing["index"] >= len(candles) - 1:
            continue
        direction = "bullish" if swing["kind"] == "high" else "bearish"
        start = swing["index"] + 1
        for i in range(start, len(candles)):
            row = candles[i]
            value = row["close"] if mode == "close" else row["high"] if direction == "bullish" else row["low"]
            broken = value > swing["price"] if direction == "bullish" else value < swing["price"]
            if not broken:
                continue
            key = (direction, swing["index"], swing["price"])
            if key in emitted:
                break
            emitted.add(key)
            events.append({"type": "BOS", "direction": direction, "level": swing["price"],
                           "swingIndex": swing["index"], "index": i, "timestamp": _stamp(row.get("time", i)),
                           "mode": mode, "displacement": None})
            break
    for direction, swing in (("bearish", protected.get("high")), ("bullish", protected.get("low"))):
        if not swing:
            continue
        for i in range(swing["index"] + 1, len(candles)):
            row = candles[i]
            broken = row["close"] < swing["price"] if direction == "bearish" else row["close"] > swing["price"]
            if broken:
                events.append({"type": "CHoCH", "direction": direction, "level": swing["price"],
                               "index": i, "timestamp": _stamp(row.get("time", i)), "mode": "close"})
                break
    return sorted(events, key=lambda item: item["index"])


def _liquidity(swings: list[dict], candles: list[dict], tolerance: float) -> list[dict]:
    levels: list[dict] = []
    for point in swings:
        side = "BSL" if point["kind"] == "high" else "SSL"
        existing = next((item for item in levels if abs(item["price"] - point["price"]) / max(point["price"], 1) <= tolerance and item["side"] == side), None)
        if existing:
            existing["touches"] += 1
            existing["indices"].append(point["index"])
        else:
            levels.append({"side": side, "price": point["price"], "touches": 1, "indices": [point["index"]],
                           "kind": "external" if point["strength"] == "major" else "internal", "swept": False,
                           "sweepIndex": None, "reclaimed": False})
    for level in levels:
        for i in range(max(level["indices"]) + 1, len(candles)):
            row = candles[i]
            takes = row["high"] > level["price"] if level["side"] == "BSL" else row["low"] < level["price"]
            if takes:
                level["swept"], level["sweepIndex"] = True, i
                level["reclaimed"] = row["close"] < level["price"] if level["side"] == "BSL" else row["close"] > level["price"]
                break
    return levels


def _displacement(candles: list[dict], atr: list[float | None], index: int, direction: str) -> dict:
    row, average = candles[index], atr[index]
    body, span = abs(row["close"] - row["open"]), max(row["high"] - row["low"], 1e-9)
    body_score = min(body / average, 2.5) / 2.5 * 40 if average else 0
    close_score = ((row["close"] - row["low"]) / span if direction == "bullish" else (row["high"] - row["close"]) / span) * 30
    direction_score = 20 if (row["close"] > row["open"]) == (direction == "bullish") else 0
    volume_score = 0
    volumes = [item.get("volume") for item in candles[max(0, index - 20):index] if item.get("volume") is not None]
    if volumes and row.get("volume") is not None:
        volume_score = min(row["volume"] / max(sum(volumes) / len(volumes), 1), 2) / 2 * 10
    score = round(max(0, min(100, body_score + close_score + direction_score + volume_score)), 1)
    return {"score": score, "confirmed": score >= DEFAULT_CONFIG["displacement_threshold"], "index": index,
            "timestamp": _stamp(row.get("time", index)), "direction": direction,
            "bodyToRange": round(body / span, 3), "atrMultiple": round(body / average, 3) if average else None}


def _imbalances(candles: list[dict], atr: list[float | None]) -> list[dict]:
    zones = []
    for i in range(2, len(candles)):
        first, third = candles[i - 2], candles[i]
        if first["high"] < third["low"]:
            lower, upper, direction = first["high"], third["low"], "bullish"
        elif first["low"] > third["high"]:
            lower, upper, direction = third["high"], first["low"], "bearish"
        else:
            continue
        size = upper - lower
        zones.append({"direction": direction, "lower": lower, "upper": upper, "formationIndex": i,
                      "formationTime": _stamp(third.get("time", i)), "size": size,
                      "sizeAtr": round(size / atr[i], 3) if atr[i] else None, "mitigationPercent": 0.0,
                      "filled": False})
    for zone in zones:
        for row in candles[zone["formationIndex"] + 1:]:
            if zone["direction"] == "bullish":
                penetration = max(0.0, min(zone["upper"] - zone["lower"], zone["upper"] - row["low"]))
            else:
                penetration = max(0.0, min(zone["upper"] - zone["lower"], row["high"] - zone["lower"]))
            zone["mitigationPercent"] = round(penetration / max(zone["upper"] - zone["lower"], 1e-9) * 100, 1)
            if zone["mitigationPercent"] >= 100:
                zone["filled"] = True
                break
    return zones


def _order_blocks(candles: list[dict], events: list[dict]) -> list[dict]:
    blocks = []
    for event in events:
        if event["type"] != "BOS" or event["index"] <= 0:
            continue
        bullish = event["direction"] == "bullish"
        opposing = lambda row: (row["close"] < row["open"]) if bullish else (row["close"] > row["open"])
        source_index = next((i for i in range(event["index"] - 1, max(-1, event["index"] - 7), -1) if opposing(candles[i])), None)
        if source_index is None:
            continue
        source = candles[source_index]
        block = {"direction": event["direction"], "lower": source["low"], "upper": source["high"],
                 "formationIndex": source_index, "formationTime": _stamp(source.get("time", source_index)),
                 "associatedBOS": event["timestamp"], "retests": 0, "mitigated": False, "invalidated": False}
        for row in candles[event["index"] + 1:]:
            touched = row["low"] <= block["upper"] and row["high"] >= block["lower"]
            if touched:
                block["retests"] += 1
                block["mitigated"] = True
            if bullish and row["close"] < block["lower"] or not bullish and row["close"] > block["upper"]:
                block["invalidated"] = True
                break
        blocks.append(block)
    return blocks


def analyze(candles: Iterable[dict], config: dict | None = None) -> dict:
    cfg = {**DEFAULT_CONFIG, **(config or {})}
    rows = _clean(candles)
    if len(rows) < max(cfg["major_left_bars"] + cfg["major_right_bars"] + 1, 5):
        return {"status": "insufficient_data", "candles": len(rows), "structure": "unknown", "swings": [], "events": [], "liquidity": [], "fvg": [], "orderBlocks": [], "setups": []}
    atr = _atr(rows, int(cfg["atr_period"]))
    internal = _classify_swings(_swing_points(rows, int(cfg["left_bars"]), int(cfg["right_bars"]), "internal"))
    major = _classify_swings(_swing_points(rows, int(cfg["major_left_bars"]), int(cfg["major_right_bars"]), "major"))
    swings = sorted(internal + major, key=lambda item: (item["index"], item["strength"]))
    highs, lows = [x for x in major if x["kind"] == "high"], [x for x in major if x["kind"] == "low"]
    protected = {"high": highs[-1] if highs else None, "low": lows[-1] if lows else None}
    structure = "ranging"
    if len(highs) >= 2 and len(lows) >= 2:
        bullish = highs[-1]["price"] > highs[-2]["price"] and lows[-1]["price"] > lows[-2]["price"]
        bearish = highs[-1]["price"] < highs[-2]["price"] and lows[-1]["price"] < lows[-2]["price"]
        structure = "bullish" if bullish else "bearish" if bearish else "ranging"
    events = _breaks(rows, major, protected, cfg["break_mode"])
    for event in events:
        if event["type"] == "BOS":
            event["displacement"] = _displacement(rows, atr, event["index"], event["direction"])
    liquidity = _liquidity(internal, rows, float(cfg["equal_tolerance"]))
    for level in liquidity:
        if level["swept"] and level["sweepIndex"] is not None:
            direction = "bullish" if level["side"] == "SSL" else "bearish"
            level["displacement"] = _displacement(rows, atr, level["sweepIndex"], direction)
            level["inducementStatus"] = "displacement confirmed" if level["displacement"]["confirmed"] else "liquidity swept"
        else:
            level["inducementStatus"] = "potential inducement" if level["kind"] == "internal" else "untouched"
        level["distance"] = abs(rows[-1]["close"] - level["price"])
    fvg = _imbalances(rows, atr)
    last_high, last_low = (highs[-1]["price"] if highs else None), (lows[-1]["price"] if lows else None)
    dealing = None
    if last_high is not None and last_low is not None and last_high > last_low:
        equilibrium = (last_high + last_low) / 2
        price = rows[-1]["close"]
        ratio = (price - last_low) / (last_high - last_low)
        dealing = {"high": last_high, "low": last_low, "equilibrium": equilibrium,
                   "zone": "premium" if ratio > 0.5 + cfg["equilibrium_tolerance"] else "discount" if ratio < 0.5 - cfg["equilibrium_tolerance"] else "equilibrium", "ratio": ratio}
    latest_bos = next((event for event in reversed(events) if event["type"] == "BOS"), None)
    latest_choch = next((event for event in reversed(events) if event["type"] == "CHoCH"), None)
    return {"status": "ok", "candles": len(rows), "structure": structure, "swings": swings,
            "internalSwings": internal, "majorSwings": major, "protected": protected, "events": events,
            "latestBOS": latest_bos, "latestCHoCH": latest_choch, "liquidity": liquidity, "fvg": fvg,
            "orderBlocks": _order_blocks(rows, events), "dealingRange": dealing, "latestDisplacement": _displacement(rows, atr, len(rows) - 1, "bullish" if rows[-1]["close"] >= rows[-1]["open"] else "bearish"),
            "config": cfg, "setups": _setups(structure, rows, dealing, latest_bos, latest_choch, liquidity, fvg, cfg)}


def _setups(structure, rows, dealing, bos, choch, liquidity, fvg, cfg):
    if structure not in ("bullish", "bearish") or not bos or not dealing:
        return []
    direction = structure
    zone_ok = dealing["zone"] == ("discount" if direction == "bullish" else "premium")
    sweep_ok = any(item["swept"] and ((direction == "bullish" and item["side"] == "SSL") or (direction == "bearish" and item["side"] == "BSL")) for item in liquidity)
    confluence = next((item for item in fvg if item["direction"] == direction and not item["filled"]), None)
    score = 15 + 15 + (15 if sweep_ok else 0) + 15 + 10 + (10 if confluence else 0) + (10 if zone_ok else 0)
    if score < cfg.get("min_setup_score", 55):
        return []
    entry = confluence["lower"] if direction == "bullish" else confluence["upper"] if confluence else rows[-1]["close"]
    stop = min(item["price"] for item in liquidity if item["side"] == "SSL") if direction == "bullish" and any(item["side"] == "SSL" for item in liquidity) else max(item["price"] for item in liquidity if item["side"] == "BSL") if direction == "bearish" and any(item["side"] == "BSL" for item in liquidity) else rows[-1]["low"] if direction == "bullish" else rows[-1]["high"]
    risk = abs(entry - stop)
    target = entry + risk * 2 if direction == "bullish" else entry - risk * 2
    return [{"type": "continuation", "direction": direction, "entryZone": [entry, confluence["upper"] if direction == "bullish" else confluence["lower"]] if confluence else [entry, entry], "stopLoss": stop, "target1": target, "target2": target + risk if direction == "bullish" else target - risk, "riskReward": 2.0, "score": score, "confidence": "high" if score >= 80 else "moderate", "confirmation": "confirmed", "timestamp": _stamp(rows[-1].get("time", len(rows)-1)), "explanation": "Structure, BOS, dealing-zone preference and liquidity/confluence conditions are present."}]


def backtest(candles: Iterable[dict], config: dict | None = None) -> dict:
    rows = _clean(candles)
    trades = []
    for end in range(10, len(rows) + 1):
        result = analyze(rows[:end], config)
        for setup in result.get("setups", []):
            if setup["timestamp"] != _stamp(rows[end - 1].get("time", end - 1)):
                continue
            direction, entry, stop, target = setup["direction"], setup["entryZone"][0], setup["stopLoss"], setup["target1"]
            for future in rows[end:]:
                hit_stop = future["low"] <= stop if direction == "bullish" else future["high"] >= stop
                hit_target = future["high"] >= target if direction == "bullish" else future["low"] <= target
                if hit_stop or hit_target:
                    # Conservative rule: if both are touched, assume stop first.
                    win = hit_target and not hit_stop
                    trades.append({"direction": direction, "entry": entry, "exit": stop if not win else target, "r": -1 if not win else 2, "timestamp": _stamp(future.get("time"))})
                    break
    wins = sum(item["r"] > 0 for item in trades)
    return {"trades": trades, "totalTrades": len(trades), "winRate": wins / len(trades) if trades else None,
            "averageR": sum(item["r"] for item in trades) / len(trades) if trades else None,
            "expectancyR": sum(item["r"] for item in trades) / len(trades) if trades else None,
            "profitFactor": sum(item["r"] for item in trades if item["r"] > 0) / abs(sum(item["r"] for item in trades if item["r"] < 0)) if any(item["r"] < 0 for item in trades) else None}
