#!/usr/bin/env python3
"""
Синхронизация и парсинг данных проекта «ВБ Лина» из Google Таблиц
в единый JSON для дашборда.

Запуск:
  python3 sync_and_build.py          # пересобрать data.json из уже выгруженных CSV
  python3 sync_and_build.py --sync   # сначала скачать свежие CSV из Google Таблиц, затем собрать data.json
"""

import argparse
import csv
import datetime as dt
import json
import os
import re
import subprocess
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
RAW_DIR = BASE_DIR / "raw"
OUT_JSON = BASE_DIR / "data.json"

PASSPORT_ID = "1Mqgvlo66XOy4O-oFojrTDJkiw3HL3FUqb1Oj-m-gi7M"
DAILY_ID = "1FK-QQnN5HGX0FYJ35bdfPMuk4M6oNsqS8f1I34YQP1o"

VAT_RATE = 1.22  # +22% НДС (подтверждено по формуле CPL в листах ВК без НДС)

# Активные каналы в дашборде (только те, что подключены к SCAN)
ALLOWED_CHANNELS = {"ВК", "Яндекс", "ОК"}

# Маппинг листов ежедневной таблицы к каналам
DAILY_KEY_CHANNEL = {
    "vk_senler_total": "ВК",
    "vk_senler_specs": "ВК",
    "vk_site_total": "ВК",
    "vk_site_specs": "ВК",
    "vk_site_start": "ВК",
    "vk_three": "ВК",
    "vk_intro": "ВК",
    "ok_daily": "ОК",
    "yd_daily": "Яндекс",
    "yd_vbm": "Яндекс",
    "avito_total": "Авито",
    "avito_vbm": "Авито",
    "avito_vbm_start": "Авито",
    "tg_daily": "Telegram",
}

PASSPORT_TABS = [
    ("dec_analytics", "Аналитика декабрь"),
    ("nov_analytics", "Анатилика 11.2026  "),
    ("oct_analytics", "Анатилика 10.2026 "),
    ("sep_analytics", "Анатилика 09.2026"),
    ("dec_budget", "Бюджет_декабрь"),
    ("nov_budget", "Бюджет_ноябрь"),
    ("nov_budget_dist", "Распределение_бюджета_ноябрь"),
    ("oct_budget_dist", "Распределение_бюджета_октябрь"),
]

DAILY_TABS = [
    ("vk_senler_total", "vk2026 ежедневный"),
    ("vk_senler_specs", "сенлер по спецам"),
    ("vk_site_total", "vk2026 посадка авито"),
    ("vk_site_specs", "вк сайт по спецам "),
    ("vk_site_start", "Вк2026 сайт менеджер старт"),
    ("ok_daily", "ОК2026 ежедневный"),
    ("yd_daily", "ЯД2026 ежедневный"),
    ("yd_vbm", "ЯД2026 вб менеджер"),
    ("avito_total", "Авито2026 общий"),
    ("avito_vbm", "Авито 2026 вб менеджер"),
    ("avito_vbm_start", "Авито 2026 вб менеджер  старт"),
    ("vk_three", "vk2026 три посадки"),
    ("vk_intro", "vk2026 вводный урк"),
    ("tg_daily", "тг2026 ежедневный"),
]


def _gsheets_export_with_retry(spreadsheet_id, out, tab, retries=4):
    import time
    for attempt in range(1, retries + 1):
        res = subprocess.run(
            ["gsheets", "readonly", "export", spreadsheet_id, out, "--format", "csv", "--sheet", tab],
            capture_output=True,
            text=True,
        )
        if res.returncode == 0:
            if res.stdout.strip():
                print(res.stdout.strip())
            return
        err = (res.stderr or "") + (res.stdout or "")
        if "429" in err or "RATE_LIMIT_EXCEEDED" in err:
            wait_s = 12 * attempt
            print(f"  [429 rate limit на листе '{tab}'] жду {wait_s} сек (попытка {attempt}/{retries})...")
            time.sleep(wait_s)
        else:
            raise RuntimeError(f"gsheets export failed for '{tab}': {err[:400]}")
    raise RuntimeError(f"gsheets export failed after {retries} retries for '{tab}'")


# GID листов для прямого HTTPS-экспорта CSV (работает автономно в launchd без лимитов gsheets API)
SHEET_GIDS = {
    (PASSPORT_ID, "dec_analytics"): "608626910",
    (PASSPORT_ID, "dec_budget"): "2015174013",
    (DAILY_ID, "vk_senler_total"): "1305797135",
    (DAILY_ID, "vk_senler_specs"): "263633677",
    (DAILY_ID, "vk_site_total"): "1008034914",
    (DAILY_ID, "vk_site_specs"): "1334571770",
    (DAILY_ID, "vk_site_start"): "706785130",
    (DAILY_ID, "ok_daily"): "28434054",
    (DAILY_ID, "yd_daily"): "1620545722",
    (DAILY_ID, "yd_vbm"): "247637203",
    (DAILY_ID, "avito_total"): "609372655",
    (DAILY_ID, "avito_vbm"): "1466581100",
    (DAILY_ID, "avito_vbm_start"): "984749592",
    (DAILY_ID, "tg_daily"): "5393845",
}


def _export_sheet_csv(spreadsheet_id, key, out, tab):
    gid = SHEET_GIDS.get((spreadsheet_id, key))
    if gid:
        url = f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}/export?format=csv&gid={gid}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = resp.read()
        if data.lstrip().startswith(b"<!DOCTYPE") or data.lstrip().startswith(b"<html"):
            raise RuntimeError(f"Google вернул HTML вместо CSV для '{tab}' (возможно, закрыли доступ по ссылке)")
        Path(out).write_bytes(data)
        print(f"Exported (direct CSV) '{tab}' -> {out} ({len(data)} bytes)")
        return
    _gsheets_export_with_retry(spreadsheet_id, out, tab)


def sync_from_google():
    import time
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    # Архивные/скрытые листы прошлых месяцев не перекачиваем, если уже есть на диске
    skip_if_exists = {
        "oct_analytics", "sep_analytics", "oct_budget_dist",
        "nov_analytics", "nov_budget", "nov_budget_dist",
        "vk_three", "vk_intro",
    }
    for key, tab in PASSPORT_TABS:
        out = RAW_DIR / f"p_{key}.csv"
        if key in skip_if_exists and out.exists():
            continue
        _export_sheet_csv(PASSPORT_ID, key, str(out), tab)
        time.sleep(0.5)
    for key, tab in DAILY_TABS:
        if ALLOWED_CHANNELS and DAILY_KEY_CHANNEL.get(key) not in ALLOWED_CHANNELS:
            continue
        out = RAW_DIR / f"d_{key}.csv"
        if key in skip_if_exists and out.exists():
            continue
        _export_sheet_csv(DAILY_ID, key, str(out), tab)
        time.sleep(0.5)


def parse_num(val):
    if val is None:
        return 0.0
    s = str(val).strip()
    if not s or s.startswith("#") or s in ("-", "—"):
        return 0.0
    s = s.replace("р.", "").replace("₽", "").replace("%", "")
    s = s.replace("\xa0", "").replace(" ", "").replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return 0.0


def parse_date_str(s, default_year=2026):
    s = (s or "").strip()
    m = re.match(r"^(\d{1,2})\.(\d{1,2})(?:\.(\d{2,4}))?$", s)
    if not m:
        return None
    d, mo, y = int(m.group(1)), int(m.group(2)), m.group(3)
    if y is None:
        yr = default_year
    else:
        yr = int(y)
        if yr < 100:
            yr += 2000
    # В некоторых листах 2026 года ошибочно вбит год 2025 в колонках дат — приводим к 2026
    if yr == 2025 and default_year == 2026:
        yr = 2026
    try:
        return dt.date(yr, mo, d).isoformat()
    except ValueError:
        return None


def norm_channel(raw):
    s = (raw or "").strip().lower()
    if "ок" in s:
        return "ОК"
    if "вк" in s or "vk" in s or "ads" in s or "адс" in s:
        return "ВК"
    if "яндекс" in s or "яд" in s or "рся" in s:
        return "Яндекс"
    if "авито" in s:
        return "Авито"
    if "тг" in s or "tg" in s or "telegram" in s:
        return "Telegram"
    return raw.strip()


def norm_funnel(raw, channel=""):
    s = (raw or "").strip().lower()
    if not s:
        return "Основная"
    if "сенлер" in s:
        return "Сенлер"
    if "новая воронка" in s or ("старт" in s and ("менедж" in s or "стаж" in s or channel == "ВК")):
        return "ВБ менеджер старт"
    if "стаж" in s or "вб менеджер" in s or "посадка 2" in s:
        return "ВБ менеджер (стажировка)"
    if "три посадки" in s:
        return "Три посадки"
    if "вводн" in s:
        return "Вводный урок"
    if "сайт" in s or "ок" in s or "авито" in s:
        return "Сайт"
    return raw.strip()


def norm_spec(raw):
    s = (raw or "").strip()
    if not s or s.lower().startswith("спец ") or s.lower() == "общий":
        return ""
    mapping = {
        "наталья": "Наташа",
        "наташа": "Наташа",
        "алина": "Алина",
        "алиса": "Алиса",
        "оля": "Оля",
        "ольга": "Оля",
        "андрей": "Андрей",
        "эдуард": "Эдуард",
        "инна": "Инна",
        "аня": "Аня",
        "рома": "Рома",
    }
    return mapping.get(s.lower(), s)


def read_csv(path):
    with open(path, encoding="utf-8") as f:
        return list(csv.reader(f))


# ---------------------------------------------------------------------------
# 1. Парсинг «Аналитика декабрь» (все 19 метрик по неделям + итог месяца)
# ---------------------------------------------------------------------------
def parse_dec_analytics():
    rows = read_csv(RAW_DIR / "p_dec_analytics.csv")
    # 5 недельных блоков по горизонтали
    week_blocks = [
        {"id": "2026-12-w1", "label": "Неделя 1 (01.12–06.12)", "start": "2026-12-01", "end": "2026-12-06", "c0": 0},
        {"id": "2026-12-w2", "label": "Неделя 2 (07.12–13.12)", "start": "2026-12-07", "end": "2026-12-13", "c0": 23},
        {"id": "2026-12-w3", "label": "Неделя 3 (14.12–20.12)", "start": "2026-12-14", "end": "2026-12-20", "c0": 46},
        {"id": "2026-12-w4", "label": "Неделя 4 (21.12–27.12)", "start": "2026-12-21", "end": "2026-12-27", "c0": 69},
        {"id": "2026-12-w5", "label": "Неделя 5 (28.12–31.12)", "start": "2026-12-28", "end": "2026-12-31", "c0": 92},
    ]

    # Для строчек без имени канала/посадки наследуем сверху внутри блока
    # Строки 2..44 (индексы 2..43) — недельные данные
    records = []
    # Базовые каналы и посадки по строкам берём из 1-й недели (если в последующих неделях ячейка пустая)
    base_channel_by_row = {}
    base_funnel_by_row = {}
    cur_ch, cur_fn = "", ""
    for r_idx in range(2, 45):
        r = rows[r_idx] if r_idx < len(rows) else []
        c_ch = r[0].strip() if len(r) > 0 else ""
        c_fn = r[1].strip() if len(r) > 1 else ""
        if c_ch.lower().startswith("итог") or c_fn.lower().startswith("итог"):
            continue
        if c_ch:
            cur_ch = norm_channel(c_ch)
            cur_fn = ""
        if c_fn:
            cur_fn = norm_funnel(c_fn, cur_ch)
        base_channel_by_row[r_idx] = cur_ch
        base_funnel_by_row[r_idx] = cur_fn

    for wb in week_blocks:
        c0 = wb["c0"]
        cur_ch, cur_fn = "", ""
        for r_idx in range(2, 45):
            r = rows[r_idx] if r_idx < len(rows) else []
            def cell(offset):
                idx = c0 + offset
                return r[idx].strip() if idx < len(r) else ""

            raw_ch = cell(0)
            raw_fn = cell(1)
            raw_sp = cell(2)

            if raw_ch.lower().startswith("итог") or raw_fn.lower().startswith("итог"):
                continue
            if r_idx in (5, 9, 11, 12, 13, 17, 21, 22, 23, 27, 31, 32, 33, 37, 41, 42, 43, 44):
                # Строки итогов и пустые разделители
                continue

            if raw_ch:
                cur_ch = norm_channel(raw_ch)
            elif r_idx in base_channel_by_row:
                cur_ch = base_channel_by_row[r_idx]

            if raw_fn:
                cur_fn = norm_funnel(raw_fn, cur_ch)
            elif r_idx in base_funnel_by_row:
                cur_fn = base_funnel_by_row[r_idx]

            spec = norm_spec(raw_sp)
            # Если спец пустой в этой неделе, но строка имеет данные — попробуем взять из Недели 1
            if not spec:
                w1_sp = rows[r_idx][2].strip() if len(rows[r_idx]) > 2 else ""
                spec = norm_spec(w1_sp)

            spend = parse_num(cell(3))
            leads = parse_num(cell(4))
            web_regs = parse_num(cell(6))
            mk_regs = parse_num(cell(9))
            watched_60 = parse_num(cell(12))
            orders = parse_num(cell(15))
            sales = parse_num(cell(18))
            revenue = parse_num(cell(19))

            if spend == 0 and leads == 0 and web_regs == 0 and orders == 0 and sales == 0 and revenue == 0:
                continue

            records.append({
                "period_id": wb["id"],
                "period_label": wb["label"],
                "start_date": wb["start"],
                "end_date": wb["end"],
                "month": "2026-12",
                "channel": cur_ch,
                "funnel": cur_fn,
                "specialist": spec or "Не указан",
                "spend_vat": round(spend, 2),
                "spend_no_vat": round(spend / VAT_RATE, 2),
                "leads": round(leads, 2),
                "web_regs": round(web_regs, 2),
                "mk_regs": round(mk_regs, 2),
                "watched_60": round(watched_60, 2),
                "orders": round(orders, 2),
                "sales": round(sales, 2),
                "revenue": round(revenue, 2),
                "has_full_funnel": True,
            })

    # Контрольные итоги из листа «Аналитика декабрь» (блок Месяц, строка R98)
    dec_sheet_total = {}
    if len(rows) > 97:
        r = rows[97]
        dec_sheet_total = {
            "spend_vat": round(parse_num(r[3]), 2),
            "leads": round(parse_num(r[4]), 2),
            "web_regs": round(parse_num(r[6]), 2),
            "mk_regs": round(parse_num(r[9]), 2),
            "watched_60": round(parse_num(r[12]), 2),
            "orders": round(parse_num(r[15]), 2),
            "sales": round(parse_num(r[18]), 2),
            "revenue": round(parse_num(r[19]), 2),
        }
    return records, dec_sheet_total


# ---------------------------------------------------------------------------
# 2. Парсинг прошлых месяцев аналитики (09.2026, 10.2026, 11.2026)
# ---------------------------------------------------------------------------
def parse_past_month_analytics(filename, month_str):
    rows = read_csv(RAW_DIR / filename)
    records = []
    cur_funnel = "Сенлер"
    cur_channel = "ВК"
    cur_period = None
    cur_start, cur_end = None, None
    yr = int(month_str.split("-")[0])

    for r in rows:
        c0 = r[0].strip() if len(r) > 0 else ""
        c1 = r[1].strip() if len(r) > 1 else ""

        if c0.lower() in ("сенлер", "сайт"):
            cur_funnel = norm_funnel(c0, "ВК")
            continue

        # Диапазон дат вида 01.11-08.11
        m = re.match(r"^(\d{1,2}\.\d{1,2})\s*[-–]\s*(\d{1,2}\.\d{1,2})$", c0)
        if m:
            cur_start = parse_date_str(m.group(1), yr)
            cur_end = parse_date_str(m.group(2), yr)
            cur_period = f"{m.group(1)}–{m.group(2)}"
            continue

        if not cur_period or not c1:
            continue
        if c1.lower() in ("общий", "таргетолог", "итог", "итого"):
            continue

        spec = norm_spec(c1)
        if not spec:
            continue
        spend = parse_num(r[2] if len(r) > 2 else "")
        leads = parse_num(r[3] if len(r) > 3 else "")
        orders = parse_num(r[4] if len(r) > 4 else "")
        sales = parse_num(r[5] if len(r) > 5 else "")
        revenue = parse_num(r[6] if len(r) > 6 else "")

        if spend == 0 and leads == 0 and orders == 0 and sales == 0 and revenue == 0:
            continue

        records.append({
            "period_id": f"{month_str}-{cur_start[-2:]}-{cur_end[-2:]}",
            "period_label": f"{cur_period}",
            "start_date": cur_start,
            "end_date": cur_end,
            "month": month_str,
            "channel": cur_channel,
            "funnel": cur_funnel,
            "specialist": spec,
            "spend_vat": round(spend, 2),
            "spend_no_vat": round(spend / VAT_RATE, 2),
            "leads": round(leads, 2),
            "web_regs": 0.0,
            "mk_regs": 0.0,
            "watched_60": 0.0,
            "orders": round(orders, 2),
            "sales": round(sales, 2),
            "revenue": round(revenue, 2),
            "has_full_funnel": False,
        })
    return records


# ---------------------------------------------------------------------------
# 3. Парсинг ежедневной таблицы (2026)
# ---------------------------------------------------------------------------
def parse_daily_standard(filename, channel, funnel, specialist, col_map, vat_included=True, max_date=None):
    """
    col_map: dict with indices for date, impressions (opt), clicks, leads, spend
    """
    rows = read_csv(RAW_DIR / filename)
    out = []
    for r in rows:
        d_idx = col_map["date"]
        if len(r) <= d_idx:
            continue
        iso = parse_date_str(r[d_idx], 2026)
        if not iso:
            continue
        if max_date and iso > max_date:
            continue
        impr = parse_num(r[col_map["impressions"]]) if "impressions" in col_map and len(r) > col_map["impressions"] else 0.0
        clicks = parse_num(r[col_map["clicks"]]) if "clicks" in col_map and len(r) > col_map["clicks"] else 0.0
        leads = parse_num(r[col_map["leads"]]) if "leads" in col_map and len(r) > col_map["leads"] else 0.0
        spend = parse_num(r[col_map["spend"]]) if "spend" in col_map and len(r) > col_map["spend"] else 0.0

        if impr == 0 and clicks == 0 and leads == 0 and spend == 0:
            continue

        spend_vat = spend if vat_included else spend * VAT_RATE
        spend_no_vat = spend / VAT_RATE if vat_included else spend

        out.append({
            "date": iso,
            "channel": channel,
            "funnel": funnel,
            "specialist": specialist,
            "impressions": round(impr),
            "clicks": round(clicks),
            "leads": round(leads),
            "spend_vat": round(spend_vat, 2),
            "spend_no_vat": round(spend_no_vat, 2),
        })
    return out


def parse_vk_specs_sheet(filename, funnel, spec_cols):
    """
    Листы «сенлер по спецам» и «вк сайт по спецам » — данные за декабрь (строки R3..R33),
    бюджет указан без НДС.
    spec_cols: list of (spec_name, spend_col, clicks_col, leads_col)
    """
    rows = read_csv(RAW_DIR / filename)
    out = []
    for r_idx in range(2, min(33, len(rows))):
        r = rows[r_idx]
        if not r:
            continue
        iso = parse_date_str(r[0], 2026)
        if not iso:
            continue
        for spec, c_sp, c_cl, c_ld in spec_cols:
            spend_no_vat = parse_num(r[c_sp]) if len(r) > c_sp else 0.0
            clicks = parse_num(r[c_cl]) if len(r) > c_cl else 0.0
            leads = parse_num(r[c_ld]) if len(r) > c_ld else 0.0
            if spend_no_vat == 0 and clicks == 0 and leads == 0:
                continue
            out.append({
                "date": iso,
                "channel": "ВК",
                "funnel": funnel,
                "specialist": spec,
                "impressions": 0,
                "clicks": round(clicks),
                "leads": round(leads),
                "spend_vat": round(spend_no_vat * VAT_RATE, 2),
                "spend_no_vat": round(spend_no_vat, 2),
            })
    return out


def parse_all_daily():
    records = []

    # 1. ВК Сенлер: за декабрь берём разбивку по спецам (без дублирования с общим листом),
    #    за январь–ноябрь берём общий лист vk2026 ежедневный (до 2026-11-30)
    records.extend(parse_vk_specs_sheet(
        "d_vk_senler_specs.csv", "Сенлер",
        [("Алина", 1, 2, 3), ("Наташа", 5, 6, 7), ("Алиса", 9, 10, 11)],
    ))
    records.extend(parse_daily_standard(
        "d_vk_senler_total.csv", "ВК", "Сенлер", "Общий (до дек.)",
        {"date": 1, "clicks": 2, "leads": 5, "spend": 7},
        vat_included=True, max_date="2026-11-30",
    ))

    # 2. ВК Сайт: за декабрь берём разбивку по спецам, за январь–ноябрь — общий лист vk2026 посадка авито
    records.extend(parse_vk_specs_sheet(
        "d_vk_site_specs.csv", "Сайт",
        [("Алина", 1, 2, 3), ("Оля", 5, 6, 7)],
    ))
    records.extend(parse_daily_standard(
        "d_vk_site_total.csv", "ВК", "Сайт", "Общий (до дек.)",
        {"date": 1, "clicks": 2, "leads": 3, "spend": 5},
        vat_included=True, max_date="2026-11-30",
    ))

    # 3. ВК ВБ менеджер старт (Оля)
    records.extend(parse_daily_standard(
        "d_vk_site_start.csv", "ВК", "ВБ менеджер старт", "Оля",
        {"date": 1, "impressions": 2, "clicks": 3, "leads": 5, "spend": 9},
        vat_included=True,
    ))

    # 4. ОК (Алина)
    records.extend(parse_daily_standard(
        "d_ok_daily.csv", "ОК", "Сайт", "Алина",
        {"date": 1, "impressions": 2, "clicks": 3, "leads": 5, "spend": 9},
        vat_included=True,
    ))

    # 5. Яндекс Директ Сайт (Андрей) и ВБ менеджер (Андрей)
    records.extend(parse_daily_standard(
        "d_yd_daily.csv", "Яндекс", "Сайт", "Андрей",
        {"date": 1, "impressions": 2, "clicks": 3, "leads": 5, "spend": 9},
        vat_included=True,
    ))
    records.extend(parse_daily_standard(
        "d_yd_vbm.csv", "Яндекс", "ВБ менеджер (стажировка)", "Андрей",
        {"date": 1, "impressions": 2, "clicks": 3, "leads": 5, "spend": 9},
        vat_included=True,
    ))

    # 6. Авито Сайт: на листе «Авито2026 общий» есть отдельные блоки Андрей (кол. 12..21) и Эдуард (кол. 23..32)
    records.extend(parse_daily_standard(
        "d_avito_total.csv", "Авито", "Сайт", "Андрей",
        {"date": 12, "impressions": 13, "clicks": 15, "leads": 18, "spend": 20},
        vat_included=True,
    ))
    records.extend(parse_daily_standard(
        "d_avito_total.csv", "Авито", "Сайт", "Эдуард",
        {"date": 23, "impressions": 24, "clicks": 26, "leads": 29, "spend": 31},
        vat_included=True,
    ))

    # 7. Авито ВБ менеджер и ВБ менеджер старт (Андрей)
    records.extend(parse_daily_standard(
        "d_avito_vbm.csv", "Авито", "ВБ менеджер (стажировка)", "Андрей",
        {"date": 1, "impressions": 2, "clicks": 3, "leads": 5, "spend": 9},
        vat_included=True,
    ))
    records.extend(parse_daily_standard(
        "d_avito_vbm_start.csv", "Авито", "ВБ менеджер старт", "Андрей",
        {"date": 1, "impressions": 2, "clicks": 3, "leads": 5, "spend": 9},
        vat_included=True,
    ))

    # 8. Прочие посадки 2026 (ВК три посадки, ВК вводный урок, Telegram)
    records.extend(parse_daily_standard(
        "d_vk_three.csv", "ВК", "Три посадки", "Общий",
        {"date": 1, "clicks": 2, "leads": 3, "spend": 5},
        vat_included=True,
    ))
    records.extend(parse_daily_standard(
        "d_vk_intro.csv", "ВК", "Вводный урок", "Общий",
        {"date": 1, "clicks": 2, "leads": 3, "spend": 5},
        vat_included=True,
    ))
    records.extend(parse_daily_standard(
        "d_tg_daily.csv", "Telegram", "Основная", "Общий",
        {"date": 1, "clicks": 2, "leads": 4, "spend": 6},
        vat_included=True,
    ))

    records.sort(key=lambda x: (x["date"], x["channel"], x["funnel"], x["specialist"]))
    return records


# ---------------------------------------------------------------------------
# 4. Парсинг планового бюджета (Бюджет_декабрь, Бюджет_ноябрь, Распределение_бюджета_октябрь)
# ---------------------------------------------------------------------------
def parse_budget_grid(filename):
    """Формат Бюджет_декабрь / Бюджет_ноябрь: R1 Площадка, R2 Посадка, R3 Специалист, R6+ даты."""
    rows = read_csv(RAW_DIR / filename)
    if len(rows) < 6:
        return []
    r_ch, r_fn, r_sp = rows[0], rows[1], rows[2]
    cols = []
    max_c = max(len(r_ch), len(r_fn), len(r_sp))
    for c in range(2, max_c):
        raw_ch = r_ch[c].strip() if c < len(r_ch) else ""
        raw_fn = r_fn[c].strip() if c < len(r_fn) else ""
        raw_sp = r_sp[c].strip() if c < len(r_sp) else ""
        if not raw_ch and not raw_sp:
            continue
        # В Бюджет_декабрь: Площадка='VK ADS', Посадка='ОК/сайт' — это канал ОК, посадка Сайт
        if "ок" in raw_fn.lower() or "ок" in raw_ch.lower():
            ch = "ОК"
            fn = "Сайт"
        else:
            ch = norm_channel(raw_ch)
            fn = norm_funnel(raw_fn, ch)
        sp = norm_spec(raw_sp) or "Общий"
        cols.append((c, ch, fn, sp))

    out = []
    for r in rows[5:]:
        if not r:
            continue
        iso = parse_date_str(r[0], 2026)
        if not iso:
            continue
        for c, ch, fn, sp in cols:
            val = parse_num(r[c]) if c < len(r) else 0.0
            if val > 0:
                out.append({
                    "date": iso,
                    "channel": ch,
                    "funnel": fn,
                    "specialist": sp,
                    "plan_budget": round(val, 2),
                })
    return out


def parse_oct_budget_dist():
    """Формат Распределение_бюджета_октябрь: R1 Таргетолог, R3 Направление, R7+ даты."""
    rows = read_csv(RAW_DIR / "p_oct_budget_dist.csv")
    if len(rows) < 7:
        return []
    r_sp, r_dir = rows[0], rows[2]
    cols = []
    for c in range(2, max(len(r_sp), len(r_dir))):
        raw_sp = r_sp[c].strip() if c < len(r_sp) else ""
        raw_dir = r_dir[c].strip() if c < len(r_dir) else ""
        if not raw_sp:
            continue
        if "ок" in raw_dir.lower():
            ch, fn = "ОК", "Сайт"
        elif "авито" in raw_dir.lower():
            ch, fn = "ВК", "Сайт"
        else:
            ch, fn = "ВК", "Сенлер"
        cols.append((c, ch, fn, norm_spec(raw_sp)))

    out = []
    for r in rows[6:]:
        if not r:
            continue
        iso = parse_date_str(r[0], 2026)
        if not iso:
            continue
        for c, ch, fn, sp in cols:
            val = parse_num(r[c]) if c < len(r) else 0.0
            if val > 0:
                out.append({
                    "date": iso,
                    "channel": ch,
                    "funnel": fn,
                    "specialist": sp,
                    "plan_budget": round(val, 2),
                })
    return out


def merge_scan_weekly(all_weekly, all_daily):
    """Подмешивает сквозную аналитику (ВК, Яндекс, ОК) за ноябрь–декабрь из raw/scan_weekly.json."""
    scan_path = RAW_DIR / "scan_weekly.json"
    if not scan_path.exists():
        scan_path = RAW_DIR / "scan_vk_weekly.json"
    if not scan_path.exists():
        return all_weekly, 0

    scan_data = json.loads(scan_path.read_text(encoding="utf-8"))
    scan_recs = scan_data.get("records") or []
    if not scan_recs:
        return all_weekly, 0

    # Индексируем существующие записи (period_id, channel, funnel, specialist)
    existing = {}
    for r in all_weekly:
        k = (r["period_id"], r["channel"], r["funnel"], r["specialist"])
        existing[k] = r

    # Суммируем ежедневные расходы/лиды для склейки со свежими неделями (4-5 дек и т.д.)
    def sum_daily(start_d, end_d, channel, funnel, spec):
        sp, ld = 0.0, 0.0
        for d in all_daily:
            if start_d <= d["date"] <= end_d and d["channel"] == channel and d["funnel"] == funnel and d["specialist"] == spec:
                sp += d["spend_vat"]
                ld += d["leads"]
        return round(sp, 2), round(ld, 2)

    applied = 0
    for sr in scan_recs:
        k = (sr["period_id"], sr["channel"], sr["funnel"], sr["specialist"])
        d_spend, d_leads = sum_daily(sr["start_date"], sr["end_date"], sr["channel"], sr["funnel"], sr["specialist"])
        if k in existing:
            rec = existing[k]
            # В декабре, если ежедневка свежее/больше, оставляем расход Паспорта (или ежедневки если в Паспорте 0)
            if rec["spend_vat"] == 0 and d_spend > 0:
                rec["spend_vat"] = d_spend
                rec["spend_no_vat"] = round(d_spend / VAT_RATE, 2)
            if rec["leads"] == 0 and d_leads > 0:
                rec["leads"] = d_leads
            rec["web_regs"] = sr["web_regs"]
            rec["mk_regs"] = sr["mk_regs"]
            rec["watched_60"] = sr["watched_60"]
            rec["orders"] = sr["orders"]
            rec["sales"] = sr["sales"]
            rec["revenue"] = sr["revenue"]
            rec["has_full_funnel"] = True
            applied += 1
        else:
            rec = {
                "period_id": sr["period_id"],
                "period_label": sr["period_label"],
                "start_date": sr["start_date"],
                "end_date": sr["end_date"],
                "month": sr["month"],
                "channel": sr["channel"],
                "funnel": sr["funnel"],
                "specialist": sr["specialist"],
                "spend_vat": d_spend,
                "spend_no_vat": round(d_spend / VAT_RATE, 2),
                "leads": d_leads,
                "web_regs": sr["web_regs"],
                "mk_regs": sr["mk_regs"],
                "watched_60": sr["watched_60"],
                "orders": sr["orders"],
                "sales": sr["sales"],
                "revenue": sr["revenue"],
                "has_full_funnel": True,
            }
            all_weekly.append(rec)
            existing[k] = rec
            applied += 1

    return all_weekly, applied


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sync", action="store_true", help="Скачать свежие данные из Google Таблиц")
    parser.add_argument("--sync-scan", action="store_true", help="Скачать свежую сквозную аналитику ВК из SCAN analytics")
    parser.add_argument("--sync-all", action="store_true", help="Скачать и Google Таблицы, и SCAN analytics")
    args = parser.parse_args()

    if args.sync or args.sync_all:
        print("Скачиваю свежие листы из Google Таблиц...")
        sync_from_google()

    if args.sync_scan or args.sync_all:
        print("Скачиваю свежую сквозную аналитику (ВК, Яндекс, ОК) из SCAN analytics...")
        subprocess.run(
            [os.sys.executable, str(BASE_DIR / "scan_client.py"), "--sync-all"],
            check=True,
        )

    dec_weekly, dec_sheet_total = parse_dec_analytics()
    nov_weekly = parse_past_month_analytics("p_nov_analytics.csv", "2026-11")
    oct_weekly = parse_past_month_analytics("p_oct_analytics.csv", "2026-10")
    sep_weekly = parse_past_month_analytics("p_sep_analytics.csv", "2026-09")

    all_weekly = sep_weekly + oct_weekly + nov_weekly + dec_weekly
    all_daily = parse_all_daily()
    all_weekly, scan_applied = merge_scan_weekly(all_weekly, all_daily)
    if scan_applied:
        print(f"Подключена сквозная аналитика из SCAN: обновлено/добавлено {scan_applied} недельных записей (ноябрь–декабрь).")
    all_plan = (
        parse_oct_budget_dist()
        + parse_budget_grid("p_nov_budget.csv")
        + parse_budget_grid("p_dec_budget.csv")
    )

    if ALLOWED_CHANNELS:
        all_daily = [r for r in all_daily if r["channel"] in ALLOWED_CHANNELS]
        all_weekly = [r for r in all_weekly if r["channel"] in ALLOWED_CHANNELS]
        all_plan = [r for r in all_plan if r["channel"] in ALLOWED_CHANNELS]

    # Уникальные справочники для фильтров
    channels = sorted({r["channel"] for r in all_daily + all_weekly + all_plan if r["channel"]})
    funnels = sorted({r["funnel"] for r in all_daily + all_weekly + all_plan if r["funnel"]})
    specialists = sorted({r["specialist"] for r in all_daily + all_weekly + all_plan if r["specialist"]})

    # Автоматическая сверка итогов декабря (по активным каналам)
    dec_weekly_active = [r for r in all_weekly if r["month"] == "2026-12"]
    dec_sum_spend = round(sum(r["spend_vat"] for r in dec_weekly_active), 2)
    dec_sum_leads = round(sum(r["leads"] for r in dec_weekly_active), 2)
    dec_sum_web = round(sum(r["web_regs"] for r in dec_weekly_active), 2)
    dec_sum_mk = round(sum(r["mk_regs"] for r in dec_weekly_active), 2)
    dec_sum_w60 = round(sum(r["watched_60"] for r in dec_weekly_active), 2)
    dec_sum_orders = round(sum(r["orders"] for r in dec_weekly_active), 2)
    dec_sum_sales = round(sum(r["sales"] for r in dec_weekly_active), 2)
    dec_sum_rev = round(sum(r["revenue"] for r in dec_weekly_active), 2)

    dec_plan_total = round(sum(r["plan_budget"] for r in all_plan if r["date"].startswith("2026-12")), 2)
    dec_daily_spend = round(sum(r["spend_vat"] for r in all_daily if r["date"].startswith("2026-12")), 2)

    audit = {
        "dec_weekly_parsed": {
            "spend_vat": dec_sum_spend,
            "leads": dec_sum_leads,
            "web_regs": dec_sum_web,
            "mk_regs": dec_sum_mk,
            "watched_60": dec_sum_w60,
            "orders": dec_sum_orders,
            "sales": dec_sum_sales,
            "revenue": dec_sum_rev,
        },
        "dec_sheet_month_total": dec_sheet_total,
        "dec_plan_budget_total": dec_plan_total,
        "dec_daily_spend_vat_total": dec_daily_spend,
    }

    payload = {
        "project": "ВБ Лина",
        "updated_at": dt.datetime.now().strftime("%d.%m.%Y %H:%M"),
        "vat_rate": VAT_RATE,
        "meta": {
            "channels": channels,
            "funnels": funnels,
            "specialists": specialists,
        },
        "daily": all_daily,
        "weekly": all_weekly,
        "budget_plan": all_plan,
        "audit": audit,
    }

    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    # Пересобираем компактный JSON и HTML-дашборд, если есть template.html
    ch_i = {v: i for i, v in enumerate(channels)}
    fn_i = {v: i for i, v in enumerate(funnels)}
    sp_i = {v: i for i, v in enumerate(specialists)}
    sd = lambda s: s[5:7] + s[8:10]
    rn = lambda x: int(x) if x == int(x) else round(x, 2)
    compact = {
        "p": payload["project"],
        "u": payload["updated_at"],
        "v": VAT_RATE,
        "c": channels,
        "f": funnels,
        "s": specialists,
        "d": [[sd(r["date"]), ch_i[r["channel"]], fn_i[r["funnel"]], sp_i[r["specialist"]], rn(r["impressions"]), rn(r["clicks"]), rn(r["leads"]), rn(r["spend_vat"])] for r in all_daily],
        "w": [[r["period_label"], sd(r["start_date"]), sd(r["end_date"]), r["month"][5:7], ch_i[r["channel"]], fn_i[r["funnel"]], sp_i[r["specialist"]], rn(r["spend_vat"]), rn(r["leads"]), rn(r["web_regs"]), rn(r["mk_regs"]), rn(r["watched_60"]), rn(r["orders"]), rn(r["sales"]), rn(r["revenue"]), 1 if r["has_full_funnel"] else 0] for r in all_weekly],
        "b": [[sd(r["date"]), ch_i[r["channel"]], fn_i[r["funnel"]], sp_i[r["specialist"]], rn(r["plan_budget"])] for r in all_plan],
    }
    compact_txt = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
    (BASE_DIR / "data_compact.json").write_text(compact_txt, encoding="utf-8")
    tpl_path = BASE_DIR / "template.html"
    if tpl_path.exists():
        html = tpl_path.read_text(encoding="utf-8").replace("/*__DATA__*/", compact_txt)
        (BASE_DIR / "dashboard.html").write_text(html, encoding="utf-8")
        site_dir = BASE_DIR / "site"
        site_dir.mkdir(parents=True, exist_ok=True)
        (site_dir / "index.html").write_text(html, encoding="utf-8")
        print(f"Обновлён HTML-дашборд: {BASE_DIR / 'dashboard.html'}")

    print(f"Готово! Сохранено в {OUT_JSON}")
    print(f"  daily rows:  {len(all_daily)}")
    print(f"  weekly rows: {len(all_weekly)} (dec: {len(dec_weekly)})")
    print(f"  plan rows:   {len(all_plan)}")
    print("\n=== СВЕРКА ДЕКАБРЯ (сумма недель vs строка «Итог все каналы» в блоке Месяц) ===")
    for k in ("spend_vat", "leads", "web_regs", "mk_regs", "watched_60", "orders", "sales", "revenue"):
        p_val = audit["dec_weekly_parsed"][k]
        s_val = audit["dec_sheet_month_total"].get(k, 0)
        diff = round(p_val - s_val, 2)
        print(f"  {k:12s}: parsed={p_val:>12,.2f} | sheet={s_val:>12,.2f} | diff={diff:+.2f}")
    print(f"\n  План бюджета декабрь: {dec_plan_total:,.2f} ₽")
    print(f"  Факт дневных (декабрь, с НДС): {dec_daily_spend:,.2f} ₽")


if __name__ == "__main__":
    main()
